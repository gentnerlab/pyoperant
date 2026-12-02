"""External buttons on the Rev D front-panel DE-9 (the button box).

Two of the button box's buttons have their own lines on the DE-9, each with
a 4.32 kOhm pull-up on the Rev D board and pulled to GND while pressed:

    EXT_HSLT_TRIG    DE-9 pin 2, GPIO 27  -> toggle the house light
    EXT_HOPPER_TRIG  DE-9 pin 6, GPIO 22  -> give one feed

(The button box's peck buttons act on the peck ports' own lines, so they
need no software here.)

ExternalButtons watches the two lines from a background thread. It reads the
level every `poll_interval` seconds rather than using pigpio edge callbacks,
which missed edges on this hardware (see raspi_gpio_._poll). A press is a
high -> low transition; holding a button does not repeat, and presses within
`lockout` seconds of the last one on the same button are ignored (debounce).

- House light: a simple toggle. The protocol takes control back at its next
  light command (panel resets when idle, night-time off, timeouts).
- Feeder: one feed of `feed_duration` seconds, unless the hopper is already up
  or another feed holds the panel's feed lock. Manual feeds are written to the
  bird's log only; they are not counted as earned feeds.
"""

import logging
import threading
import time
from collections import Counter

from pyoperant import components

logger = logging.getLogger(__name__)

LIGHT_GPIO = 27   # EXT_HSLT_TRIG, DE-9 pin 2
FEED_GPIO = 22    # EXT_HOPPER_TRIG, DE-9 pin 6
DEFAULT_FEED_DURATION = 2.0


def manual_feed_duration(parameters):
    """Duration of one manual feed for a bird, from its protocol parameters.

    Uses the bird's `reward_value` (TwoAltChoiceExp and protocols built on it
    keep one per stimulus class under `classes`): the most common value, the
    shorter one on a tie. Falls back to DEFAULT_FEED_DURATION.
    """
    classes = (parameters or {}).get('classes')
    values = []
    if isinstance(classes, dict):
        for c in classes.values():
            if isinstance(c, dict):
                v = c.get('reward_value')
                if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                    values.append(float(v))
    if not values:
        return DEFAULT_FEED_DURATION
    counts = Counter(values)
    best = max(counts.values())
    return min(v for v, n in counts.items() if n == best)


class ExternalButtons(object):
    """Watch the house-light and feeder buttons and act on presses.

    Parameters
    ----------
    read_fn : callable(channel) -> bool
        Reads a GPIO level (True = high = not pressed).
    panel : object
        Needs `house_light` (with on(), off() and an `is_on` attribute),
        `hopper` (with check() and feed(dur)), and `feed_lock` (a Lock shared
        with the panel's reward()).
    feed_duration : float
        Seconds per manual feed.
    """

    def __init__(self, read_fn, panel, feed_duration=DEFAULT_FEED_DURATION,
                 light_channel=LIGHT_GPIO, feed_channel=FEED_GPIO,
                 poll_interval=0.05, lockout=0.3, log=None, clock=time.monotonic):
        self.read_fn = read_fn
        self.panel = panel
        self.feed_duration = float(feed_duration)
        self.channels = {'light': light_channel, 'feed': feed_channel}
        self.poll_interval = poll_interval
        self.lockout = lockout
        self.log = log or logger
        self.clock = clock
        self._last = {'light': True, 'feed': True}      # idle level is high
        self._last_press = {'light': None, 'feed': None}
        self._stop = threading.Event()
        self._thread = None
        self._feed_thread = None

    # -- polling -------------------------------------------------------
    def step(self):
        """Read both buttons once and act on any new press. Returns the list
        of buttons pressed in this step (for tests and logging)."""
        pressed = []
        now = self.clock()
        for name, channel in self.channels.items():
            try:
                level = bool(self.read_fn(channel))
            except Exception as err:      # a bad read must never kill the thread
                self.log.debug('external button read failed on GPIO %s: %s', channel, err)
                continue
            was = self._last[name]
            self._last[name] = level
            if was and not level:          # high -> low: a press
                last = self._last_press[name]
                if last is not None and now - last < self.lockout:
                    continue
                self._last_press[name] = now
                pressed.append(name)
        for name in pressed:
            if name == 'light':
                self._toggle_light()
            else:
                self._start_feed()
        return pressed

    def _run(self):
        self.log.info('external buttons: watching GPIO %s (house light) and GPIO %s (feeder)',
                      self.channels['light'], self.channels['feed'])
        while not self._stop.is_set():
            self.step()
            self._stop.wait(self.poll_interval)

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name='external-buttons', daemon=True)
            self._thread.start()
        return self

    def stop(self, timeout=1.0):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)

    # -- actions -------------------------------------------------------
    def _toggle_light(self):
        light = self.panel.house_light
        try:
            if getattr(light, 'is_on', None) is False:
                light.on()
                self.log.info('external button: house light on')
            else:
                light.off()
                self.log.info('external button: house light off')
        except Exception as err:
            self.log.warning('external button: house light toggle failed: %s', err)

    def _start_feed(self):
        # Feed in its own thread so the polling loop (and the light button)
        # stays responsive during the feed.
        if self._feed_thread is not None and self._feed_thread.is_alive():
            self.log.info('external button: feed skipped, a manual feed is in progress')
            return
        self._feed_thread = threading.Thread(target=self.feed_once, name='external-feed', daemon=True)
        self._feed_thread.start()

    def feed_once(self):
        """Give one manual feed unless the hopper is busy. Returns True if fed."""
        lock = self.panel.feed_lock
        if not lock.acquire(blocking=False):
            self.log.info('external button: feed skipped, the hopper is in use')
            return False
        try:
            hopper = self.panel.hopper
            if hopper.check():
                self.log.info('external button: feed skipped, the hopper is already up')
                return False
            hopper.feed(dur=self.feed_duration)
            self.log.info('external button: manual feed, %.2f s (not counted as an earned feed)',
                          self.feed_duration)
            return True
        except components.ComponentError as err:
            self.log.warning('external button: manual feed failed: %s', err)
            return False
        except Exception as err:   # e.g. Hopper.feed's assert that dur > max_lag
            self.log.warning('external button: manual feed not given (%s: %s)',
                             type(err).__name__, err)
            return False
        finally:
            lock.release()
