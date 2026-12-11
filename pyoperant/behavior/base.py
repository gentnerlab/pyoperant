import logging, traceback
import os, sys, socket, time
import datetime as dt
from pyoperant import utils, components, local, hwio
from pyoperant import ComponentError, InterfaceError
from pyoperant.behavior import shape
import random
import zmq
from zmq.log.handlers import PUBHandler

try:
    import simplejson as json
except ImportError:
    import json

def _log_except_hook(*exc_info):
    text = "".join(traceback.format_exception(*exc_info))
    logging.error("Unhandled exception: %s", text)


EMAIL_OCCURRENCE_THRESHOLD = 3


class _EmailOccurrenceFilter(logging.Filter):
    """Suppresses repetitive, non-urgent email notifications so the
    experimenter isn't overwhelmed by routine warnings/errors. Every
    record still reaches the local log file regardless -- this filter is
    only attached to the email handler, not the root logger.

    Always lets a record through immediately:
      - CRITICAL records (hardware failures via log_error_callback)
      - Unhandled top-level exceptions (_log_except_hook above) -- these
        may be the last thing the process ever logs if it's about to
        crash, so they can't wait for a count threshold that assumes
        there will be a "next occurrence"
      - shape.py's block-progress messages, since the experimenter
        wants those in real time to track a bird's shaping progress
      - ERROR-level and RESOLVED-tagged records from
        ALWAYS_IMMEDIATE_ERROR_OR_RESOLVED_FUNCS (see below)

    Everything else (routine warnings/errors -- e.g. hopper hiccups)
    only starts emailing once it's recurred EMAIL_OCCURRENCE_THRESHOLD
    times in this process. Grouped by where in the code it was logged
    from (module + function), not the exact message text, which often
    varies with the specific error -- this answers "is this kind of
    problem happening repeatedly," not "is this exact string repeating."
    Once the threshold is hit, later occurrences of that same
    module/function/level keep emailing too, not just the Nth one.

    Occurrence-count only for now (no time-window/rolling escalation) --
    can be refined later if a low-grade but persistent issue needs to
    escalate before hitting the raw count.
    """
    ALWAYS_IMMEDIATE_FUNCS = frozenset([("base", "_log_except_hook")])

    # Real gap found and fixed 2026-09-21 (see project_vocal_recorder
    # memory): a one-shot ERROR/RESOLVED pair from the SAME (module,
    # funcName, levelno) key -- e.g. song_recording.monitor's device-loss
    # ERROR followed by its RESOLVED WARNING follow-up -- can never reach
    # EMAIL_OCCURRENCE_THRESHOLD within one process's lifetime (confirmed
    # empirically: only 2 occurrences of that key ever fire per episode,
    # and a fresh process after a supervisor restart resets the counter
    # to zero anyway). Despite code comments elsewhere describing these
    # as "the signal meant to reach someone via email," this was never
    # actually verified against this filter and was silently never
    # emailing anyone.
    #
    # Fixed with a NARROWER exemption than ALWAYS_IMMEDIATE_FUNCS above
    # (module+funcName only, every level) -- these functions ALSO have a
    # legitimately-repeating WARNING ("still retrying") with no bound on
    # some paths (song_recording.monitor's mid-session device watchdog
    # has no give-up-and-exit today, unlike its startup-retry sibling),
    # so blanket-exempting the whole function risks the opposite problem:
    # emailing once per backoff cycle for the entire duration of a real,
    # extended outage. Only ERROR-level records and RESOLVED-tagged
    # follow-ups bypass the threshold here; the routine "still retrying"
    # WARNING stays subject to it -- if there are enough of those to
    # actually hit the threshold, that's itself a legitimate reason to
    # escalate, exactly the original design's intent, just correctly
    # gated now.
    ALWAYS_IMMEDIATE_ERROR_OR_RESOLVED_FUNCS = frozenset([
        ("monitor", "_open_stream_with_retry"),
        ("monitor", "_check_device_health"),
        ("monitor", "_on_chunk_received"),
    ])

    def __init__(self, threshold=EMAIL_OCCURRENCE_THRESHOLD):
        super(_EmailOccurrenceFilter, self).__init__()
        self.threshold = threshold
        self._counts = {}

    def filter(self, record):
        if record.levelno >= logging.CRITICAL:
            return True
        if record.module == "shape":
            return True
        if (record.module, record.funcName) in self.ALWAYS_IMMEDIATE_FUNCS:
            return True
        if (record.module, record.funcName) in self.ALWAYS_IMMEDIATE_ERROR_OR_RESOLVED_FUNCS:
            if record.levelno >= logging.ERROR or "RESOLVED" in record.getMessage():
                return True

        key = (record.module, record.funcName, record.levelno)
        count = self._counts.get(key, 0) + 1
        self._counts[key] = count
        return count >= self.threshold


class BaseExp(object):
    """Base class for an experiment.

    Keyword arguments:
    name -- name of this experiment
    desc -- long description of this experiment
    debug -- (bool) flag for debugging (default=False)
    light_schedule  -- the light schedule for the experiment. either 'sun' or
        a tuple of (starttime,endtime) tuples in (hhmm,hhmm) form defining
        time intervals for the lights to be on
    experiment_path -- path to the experiment
    stim_path -- path to stimuli (default = <experiment_path>/stims)
    subject -- identifier of the subject
    panel -- instance of local Panel() object

    Methods:
    run() -- runs the experiment

    """
    # A session that raises goes back to idle, and idle starts the next
    # session straight away. If the error is permanent (e.g. the process
    # started while another one still held the sound card, so PortAudio
    # never saw an output device), that loops every few ms forever:
    # millions of sessions, a multi-GB log, no trials. After this many
    # sessions in a row that each failed within FAST_FAIL_SECONDS of
    # starting, exit(1) instead, so whatever supervises behave (e.g. a
    # restart cron) starts a fresh process.
    MAX_FAST_FAILED_SESSIONS = 20
    FAST_FAIL_SECONDS = 10.0

    def __init__(self,
                 name='',
                 description='',
                 debug=False,
                 filetime_fmt='%Y%m%d%H%M%S',
                 light_schedule='sun',
                 idle_poll_interval = 60.0,
                 experiment_path='',
                 stim_path='',
                 subject='',
                 panel=None,
                 panel_hw_id=None,
                 panel_name=None,
                 log_handlers=None,
                 *args, **kwargs):
        super(BaseExp,  self).__init__()

        self.name = name
        self.description = description
        self.debug = debug
        self.timestamp = dt.datetime.now().strftime(filetime_fmt)
        self.parameters = kwargs
        self.parameters['filetime_fmt'] = filetime_fmt
        self.parameters['light_schedule'] = light_schedule
        self.parameters['idle_poll_interval'] = idle_poll_interval

        self.parameters['experiment_path'] = experiment_path
        if stim_path == '':
            self.parameters['stim_path'] = os.path.join(experiment_path,'stims')
        else:
            self.parameters['stim_path'] = stim_path
        self.parameters['subject'] = subject

        # configure logging
        self.parameters['log_handlers'] = log_handlers if log_handlers is not None else []
        self.log_config()

        self.req_panel_attr= ['house_light',
                              'reset',
                              ]
        self.panel = panel
        # panel_hw_id (preferred) / panel_name (legacy, pre-2026-09) both
        # select which PANELS[...] hardware-interface class this run
        # controls (see local_pi_revd.py's PANELS dict) -- e.g. "1" for
        # a board with one wired panel. Renamed to stop colliding with
        # rpioperantctl's own, unrelated "panel" column in
        # panel_subject_behavior, which means the box's HOSTNAME, not a
        # hardware-class lookup key -- same word, two different layers.
        # Both keys are always mirrored into self.parameters with the
        # same resolved value, whichever one the caller supplied, so any
        # existing config.json (already deployed fleet-wide with
        # "panel_name") and any code still reading that key directly --
        # including glab_behaviors, a private repo not auditable from
        # here -- keep working unchanged.
        resolved_panel_hw_id = panel_hw_id if panel_hw_id is not None else panel_name
        self.parameters['panel_hw_id'] = resolved_panel_hw_id
        self.parameters['panel_name']  = resolved_panel_hw_id
        if resolved_panel_hw_id is not None:
            self.log.debug('panel %s initialized' % resolved_panel_hw_id)

        if 'shape' not in self.parameters or self.parameters['shape'] not in ['block1', 'block2', 'block3', 'block4', 'block5']:
            self.parameters['shape'] = None

        self.shaper = shape.Shaper(self.panel, self.log, self.parameters, self.log_error_callback)

    def save(self):
        self.snapshot_f = os.path.join(self.parameters['experiment_path'], self.timestamp+'.json')
        with open(self.snapshot_f, 'w') as config_snap:
            json.dump(self.parameters, config_snap, sort_keys=True, indent=4)

    def log_config(self):

        self.log_file = os.path.join(self.parameters['experiment_path'], self.parameters['subject'] + '.log')

        if self.debug:
            self.log_level = logging.DEBUG
        else:
            self.log_level = logging.INFO

        sys.excepthook = _log_except_hook # send uncaught exceptions to log file

        logging.basicConfig(filename=self.log_file,
                            level=self.log_level,
                            format='"%(asctime)s","%(levelname)s","%(message)s"')
        self.log = logging.getLogger()

        # setup ZMQ log handler
        ctx = zmq.Context()
        pub = ctx.socket(zmq.PUB)
        pub.bind('tcp://*:31967')
        self.pub_handler = PUBHandler(pub)
        self.pub_handler.root_topic = socket.gethostname()
        self.log.addHandler(self.pub_handler)


        if 'email' in self.parameters['log_handlers']:
            experimenter = self.parameters.get('experimenter')
            experimenter_email = experimenter.get('email') if isinstance(experimenter, dict) else None

            if not experimenter_email or '@' not in experimenter_email:
                # 'email' in log_handlers with no valid experimenter.email
                # to send to used to be a hard crash here (KeyError) --
                # experimenter.email is easy to leave unset when copying a
                # config.json. Log locally and keep running instead of
                # taking down the whole experiment over a notification
                # setting.
                self.log.warning(
                    "'email' is in log_handlers but experimenter.email is "
                    "missing or invalid in this subject's config.json -- "
                    "email notifications are disabled for this session, "
                    "logging to file only."
                )
            else:
                from pyoperant.local import SMTP_CONFIG
                from logging import handlers
                SMTP_CONFIG['toaddrs'] = [experimenter_email,]

                email_handler = handlers.SMTPHandler(**SMTP_CONFIG)
                email_handler.setLevel(logging.WARNING)
                email_handler.addFilter(_EmailOccurrenceFilter())

                heading = '%s\n' % (self.parameters['subject'])
                formatter = logging.Formatter(heading+'%(levelname)s at %(asctime)s:\n%(message)s')
                email_handler.setFormatter(formatter)

                self.log.addHandler(email_handler)

    def check_light_schedule(self):
        """returns true if the lights should be on"""
        return utils.check_time(self.parameters['light_schedule'])

    def check_session_schedule(self):
        """returns True if the subject should be running sessions"""
        return False

    def panel_reset(self):
        try:
            self.panel.reset()
        except components.ComponentError as err:
            self.log.error("component error: %s" % str(err))

    def run(self):

        for attr in self.req_panel_attr:
            assert hasattr(self.panel,attr)
        self.panel_reset()
        self.save()
        self.init_summary()

        self.log.info('%s: running %s with parameters in %s' % (self.name,
                                                                self.__class__.__name__,
                                                                self.snapshot_f,
                                                                )
                      )
        if self.parameters['shape']:
                self.shaper.run_shape(self.parameters['shape'])
        while True: #is this while necessary
            utils.run_state_machine(start_in='idle',
                                    error_state='idle',
                                    error_callback=self.log_error_callback,
                                    idle=self._run_idle,
                                    sleep=self._run_sleep,
                                    session=self._run_session,
                                    free_food_block=self._free_food
                                    )

    def _run_idle(self):
        self.log.debug('Starting _run_idle')
        if self.check_light_schedule() == False:
            return 'sleep'
        elif self.check_session_schedule():
            if self._check_free_food_block(): return 'free_food_block'
            return 'session'
        else:
            self.panel_reset()
            self.log.debug('idling...')
            utils.wait(self.parameters['idle_poll_interval'])
            return 'idle'



    # defining functions for sleep
    def sleep_pre(self):
        self.log.debug('lights off. going to sleep...')
        return 'main'

    def sleep_main(self):
        """ reset expal parameters for the next day """
        self.log.debug('sleeping...')
        self.panel.house_light.off()
        utils.wait(self.parameters['idle_poll_interval'])
        if self.check_light_schedule() == False:
            return 'main'
        else:
            return 'post'

    def sleep_post(self):
        self.log.debug('ending sleep')
        self.panel.house_light.on()
        self.init_summary()
        return None

    def _run_sleep(self):
        utils.run_state_machine(start_in='pre',
                                error_state='post',
                                error_callback=self.log_error_callback,
                                pre=self.sleep_pre,
                                main=self.sleep_main,
                                post=self.sleep_post)
        return 'idle'

    # session
    def _wait_block(self, t_min, t_max, next_state):
        def temp():
            if t_min == t_max:
                t = t_max
            else:
                t = random.randrange(t_min, t_max)
            utils.wait(t)
            return next_state

        return temp

    def _check_free_food_block(self):
        """ Checks if it is currently a free food block
        """
        if 'free_food_schedule' in self.parameters:
            if utils.check_time(self.parameters['free_food_schedule']):
                return True

    def free_food_pre(self):
        self.log.debug('Buffet starting.')
        return 'main'

    def free_food_main(self):
        """ reset expal parameters for the next day """
        self.log.debug('Starting Free Food main.')
        utils.run_state_machine(start_in='wait',
                                error_state='wait',
                                error_callback=self.log_error_callback,
                                wait=self._wait_block(5, 5, 'food'),
                                food=self.deliver_free_food(10, 'checker'),
                                checker=self.food_checker('wait')
                                )

        if not utils.check_time(self.parameters['free_food_schedule']):
            return 'post'
        else:
            return 'main'

    def food_checker(self, next_state):
        #should we still be giving free food?
        def temp():
            if 'free_food_schedule' in self.parameters:
                if utils.check_time(self.parameters['free_food_schedule']):
                    return next_state
            return None
        return temp

    def free_food_post(self):
        self.log.debug('Free food over.')
        return None

    def _free_food(self):
        self.log.debug('Starting _free_food')
        utils.run_state_machine(start_in='pre',
                                error_state='post',
                                error_callback=self.log_error_callback,
                                pre=self.free_food_pre,
                                main=self.free_food_main,
                                post=self.free_food_post)
        return 'idle'

    def deliver_free_food(self, value, next_state):
        """ reward function with no frills
        """

        def temp():
            self.log.debug('Doling out some free food.')

            try:
                reward_event = self.panel.reward(value=value)
            except:
                self.log.warning("Hopper did not drop on free food")

            return next_state

        return temp

    def session_pre(self):
        return 'main'

    def session_main(self):
        return 'post'

    def session_post(self):
        return None

    def emergency_shutdown(self):
        """Called by scripts/behave's SIGTERM/SIGINT handler when the
        process is being killed, so a subclass can release any resource a
        bare sys.exit() wouldn't reach -- e.g. a background daemon thread
        holding a hardware device open (see Lights._stop_monitor()).

        Unlike session_post(), which only runs at the natural end of a
        session, this must be safe to call from ANY state -- including
        before any session has ever started -- and must never raise, since
        it runs from inside a signal handler with process exit right
        behind it. Default is a no-op; most protocols have nothing here to
        clean up beyond what process exit already reclaims for free.
        """
        return None

    def _run_session(self):
        self._session_errors = 0
        started = time.time()
        utils.run_state_machine(start_in='pre',
                                error_state='post',
                                error_callback=self.log_error_callback,
                                pre=self.session_pre,
                                main=self.session_main,
                                post=self.session_post)
        self._check_fast_failures(self._session_errors > 0,
                                  time.time() - started)
        return 'idle'

    def _check_fast_failures(self, failed, duration_s):
        """Counts consecutive sessions that failed within FAST_FAIL_SECONDS;
        at MAX_FAST_FAILED_SESSIONS, logs once and exits -- see the comment
        on MAX_FAST_FAILED_SESSIONS. Any other session resets the count."""
        if failed and duration_s < self.FAST_FAIL_SECONDS:
            self._fast_failed_sessions = getattr(self, '_fast_failed_sessions', 0) + 1
        else:
            self._fast_failed_sessions = 0
        if self._fast_failed_sessions < self.MAX_FAST_FAILED_SESSIONS:
            return
        self.log.critical(
            '%d sessions in a row failed within %.0f s of starting; exiting '
            'so the behavior is restarted in a fresh process'
            % (self._fast_failed_sessions, self.FAST_FAIL_SECONDS))
        try:
            self.emergency_shutdown()
        except Exception:
            self.log.exception('emergency_shutdown() raised; exiting anyway.')
        sys.exit(1)


    # gentner-lab specific functions
    def init_summary(self):
        """ initializes an empty summary dictionary """
        self.summary = {'trials': 0,
                        'feeds': 0,
                        'hopper_failures': 0,
                        'hopper_wont_go_down': 0,
                        'hopper_already_up': 0,
                        'responses_during_feed': 0,
                        'responses': 0,
                        'last_trial_time': [],
                        }

    def write_summary(self):
        """ takes in a summary dictionary and options and writes to the bird's summaryDAT"""
        summary_file = os.path.join(self.parameters['experiment_path'],self.parameters['subject'][1:]+'.summaryDAT')
        with open(summary_file,'w') as f:
            f.write("Trials this session: %s\n" % self.summary['trials'])
            f.write("Last trial run @: %s\n" % self.summary['last_trial_time'])
            f.write("Feeder ops today: %i\n" % self.summary['feeds'])
            f.write("Hopper failures today: %i\n" % self.summary['hopper_failures'])
            f.write("Hopper won't go down failures today: %i\n" % self.summary['hopper_wont_go_down'])
            f.write("Hopper already up failures today: %i\n" % self.summary['hopper_already_up'])
            f.write("Responses during feed: %i\n" % self.summary['responses_during_feed'])
            f.write("Rf'd responses: %i\n" % self.summary['responses'])

    def log_error_callback(self, err):
        self._session_errors = getattr(self, '_session_errors', 0) + 1
        if err.__class__ is InterfaceError or err.__class__ is ComponentError:
            self.log.critical(str(err))
        else:
            # Previously silently discarded any error that wasn't
            # InterfaceError/ComponentError, so a session could fail on
            # every single trial (e.g. a bug in trial_pre()) with nothing
            # in the log to explain why. Always log, with a traceback.
            self.log.error("Unhandled exception: %s", err, exc_info=True)
