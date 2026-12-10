# -*- coding: utf-8 -*-
"""
local_pi_revd.py -- Panel configuration for Magpi client Rev D boards.

Rev D boards use a servo-driven hopper on PCA9685 U7 (I2C address 0x45).
The hopper servo channel is defined by HOPPER_SERVO_CHANNEL (channel 0,
HOPPER_CTL). The second PCA9685 runs at 50 Hz. The lights PCA9685 (U1) is
at address 0x55 and runs at 1000 Hz as before.

up_angle and down_angle must be tuned empirically for each physical panel.
Set hopper_up_angle/hopper_down_angle in that bird's config.json to override
the defaults below (PiPanel.__init__) for a specific box -- do not hand-edit
this file per box; it should stay identical across the whole fleet so it
can be git-pulled cleanly everywhere. See Section 6.4 of the lab manual for
the tuning procedure.

hopper_release (default False; panel_config.json) stops the servo's PWM
pulse once the hopper has settled down, for servos that jitter at rest.

Do not use this file on Rev C boards. The board revision is detected
automatically by local.py reading /etc/magpi_revision.
"""
from pyoperant import hwio, components, panels, utils
from pyoperant.interfaces import raspi_gpio_, pyaudio_
from pyoperant import InterfaceError
import socket
import threading
import time

# PCA9685 I2C addresses — must match hardware address pin wiring on the board
LIGHTS_PCA9685_ADDRESS = 0x55  # U1: A0, A2, A4 pulled high
SERVO_PCA9685_ADDRESS  = 0x45  # U7: A0, A2 pulled high

# USB microphone (for pyoperant.song_recording, enabled via a bird's
# config.json -- see pyoperant.behavior.lights). Substring match against
# PortAudio device names, not an exact match or index -- run
# `python3 -m pyoperant.song_recording.monitor --list-devices` on this
# board to confirm the exact string a given mic reports.
AUDIO_INPUT_DEVICE = 'UMIK-1'

INPUTS = [5,   # Hopper IR
          6,   # Left IR
          13,  # Center IR
          26,  # Right IR
          23,  # IR 1
          24,  # IR 2
          25,  # IR 3
          9,   # IR 4
          11,  # IR 5
          10,  # IR 6
          ]

HOPPER_SERVO_CHANNEL = 0  # HOPPER_CTL — PCA9685 U7 channel 0

AUX_SERVO_OUTPUTS = [1,  # AUX_SERVO_1 — PCA9685 U7 channel 1
                     2,  # AUX_SERVO_2 — PCA9685 U7 channel 2
                     3,  # AUX_SERVO_3 — PCA9685 U7 channel 3
                     4,  # AUX_SERVO_4 — PCA9685 U7 channel 4
                     ]





PWM_OUTPUTS = [0,   # HOUSELIGHT_R
               1,   # HOUSELIGHT_G
               2,   # HOUSELIGHT_B
               3,   # HOUSELIGHT_W
               4,   # LFT_LED
               5,   # CTR_LED
               6,   # RGT_LED
               7,   # AUX_LED_1
               8,   # AUX_LED_2
               9,   # AUX_LED_3
               10,  # AUX_LED_4
               # The Rev D respin dropped Rev C's AUX_LED_5/6 and moved the cue
               # down from Rev C's 13-15 to 11-13 (U1 pins 18-20 via R22/R23/R39,
               # per the Rev D netlist); channels 14 and 15 are not connected.
               11,  # RGB_CUE_R
               12,  # RGB_CUE_G
               13,  # RGB_CUE_B
               ]


class PiPanel(panels.BasePanel):
    """Panel class for Rev D Magpi clients (servo hopper)."""
    def __init__(self, id=None, *args, hopper_up_angle=45, hopper_down_angle=10,
                 hopper_release=False, mic_serial=None, external_buttons=True, **kwargs):
        super(PiPanel, self).__init__(*args, **kwargs)
        self.id = id
        self.pwm_outputs = []
        # This box's installed UMIK-1 serial number -- hardware identity
        # that belongs to the physical box, not whichever bird is
        # currently assigned to it, same reasoning as hopper_up_angle/
        # hopper_down_angle below (set via panel_config.json, not this
        # file -- see utils.load_panel_config()). Just stored here for
        # pyoperant.behavior.lights to cross-check against the actual
        # synced calibration file's own header (catches a stale/wrong
        # sync) -- see pyoperant.song_recording.calibration.
        self.mic_serial = mic_serial

        # define interfaces
        # RaspberryPiInterface initialises both PCA9685 chips on Rev D:
        #   self.pwm       — U1 at 0x55, 1000 Hz (lights)
        #   self.pwm_servo — U7 at 0x45, 50 Hz  (servo)
        self.interfaces['raspi_gpio_'] = raspi_gpio_.RaspberryPiInterface(
            device_name='pi',
            lights_address=LIGHTS_PCA9685_ADDRESS,
            servo_address=SERVO_PCA9685_ADDRESS)
        self.interfaces['pyaudio'] = pyaudio_.PyAudioInterface()

        # define inputs
        for in_chan in INPUTS:
            self.inputs.append(hwio.BooleanInput(interface=self.interfaces['raspi_gpio_'],
                                                 params={'channel': in_chan}))

        # PWM outputs (lights chip)
        for pwm_out_chan in PWM_OUTPUTS:
            self.pwm_outputs.append(hwio.PWMOutput(interface=self.interfaces['raspi_gpio_'],
                                                   params={'channel': pwm_out_chan}))

        # Servo output — hopper on HOPPER_SERVO_CHANNEL, routed to U7 at 0x45 via servo=True
        self.hopper_servo = hwio.PWMOutput(interface=self.interfaces['raspi_gpio_'],
                                           params={'channel': HOPPER_SERVO_CHANNEL, 'servo': True})

        # Auxiliary servo outputs on channels 1-4 (AUX_SERVO_1 through AUX_SERVO_4)
        self.aux_servos = []
        for ch in AUX_SERVO_OUTPUTS:
            self.aux_servos.append(hwio.PWMOutput(interface=self.interfaces['raspi_gpio_'],
                                                  params={'channel': ch, 'servo': True}))

        self.speaker = hwio.AudioOutput(interface=self.interfaces['pyaudio'])

        # Microphone — shares the panel's existing PyAudioInterface/PortAudio
        # context with the speaker rather than opening a second one. Used
        # by pyoperant.song_recording when song_recording is enabled in a
        # bird's config.json; harmless/unused otherwise.
        self.microphone = hwio.AudioInput(interface=self.interfaces['pyaudio'],
                                          params={'device_name': AUDIO_INPUT_DEVICE,
                                                  'sample_rate': 48000,
                                                  'channels': 1})

        # assemble inputs into components
        # pwm_outputs indices: 0=HOUSELIGHT_R, 1=G, 2=B, 3=W,
        #                      4=LFT_LED, 5=CTR_LED, 6=RGT_LED,
        #                      7=AUX_LED_1, 8=AUX_LED_2, 9=AUX_LED_3, 10=AUX_LED_4,
        #                      11=RGB_CUE_R, 12=RGB_CUE_G, 13=RGB_CUE_B
        self.left = components.PeckPort(IR=self.inputs[1], LED=self.pwm_outputs[4],
                                          name='l', inverted=False)
        self.center = components.PeckPort(IR=self.inputs[2], LED=self.pwm_outputs[5],
                                          name='c', inverted=False)
        self.right  = components.PeckPort(IR=self.inputs[3], LED=self.pwm_outputs[6],
                                          name='r', inverted=False)

        # Servo hopper — up_angle/down_angle default to the values below,
        # overridden per box via hopper_up_angle/hopper_down_angle in that
        # bird's config.json (see the module docstring).
        self.hopper = components.Hopper(IR=self.inputs[0],
                                        servo=self.hopper_servo,
                                        up_angle=hopper_up_angle,
                                        down_angle=hopper_down_angle,
                                        inverted=False,
                                        release=hopper_release)

        # House Light (RGBW LED strip via PWM channels 0-3)
        self.house_light = components.LEDStripHouseLight(
            lights=[self.pwm_outputs[0],
                    self.pwm_outputs[1],
                    self.pwm_outputs[2],
                    self.pwm_outputs[3]])

        # RGB cue light (pwm_outputs[11]=RGB_CUE_R, [12]=RGB_CUE_G, [13]=RGB_CUE_B — PCA9685 channels 11/12/13)
        self.cue = components.RGBLight(red=self.pwm_outputs[11],
                                       green=self.pwm_outputs[12],
                                       blue=self.pwm_outputs[13],
                                       name='cue')

        # define reward & punishment methods
        # reward() holds feed_lock, so a feed from the button box's feeder
        # button (pyoperant.external_buttons) never overlaps the protocol's.
        self.feed_lock = threading.Lock()
        self.punish = self.house_light.punish

        # Button box on the front-panel DE-9: house-light and feeder buttons.
        # Started by scripts/behave (start_external_buttons), not here, so the
        # panel test and servo tuning are unaffected. external_buttons=False
        # in panel_config.json turns it off for this box.
        self.external_buttons = bool(external_buttons)
        self._external_buttons = None

    def reward(self, value=2.0):
        with self.feed_lock:
            return self.hopper.reward(value=value)

    def start_external_buttons(self, feed_duration=2.0, log=None):
        """Start watching the button box's house-light (GPIO 27) and feeder
        (GPIO 22) buttons. Returns the watcher, or None if turned off."""
        if not self.external_buttons or self._external_buttons is not None:
            return self._external_buttons
        from pyoperant import external_buttons as eb
        gpio = self.interfaces['raspi_gpio_']
        for ch in (eb.LIGHT_GPIO, eb.FEED_GPIO):
            gpio._config_read(ch)   # inputs; the board has 4.32 kOhm pull-ups
        self._external_buttons = eb.ExternalButtons(
            read_fn=gpio._read_bool, panel=self,
            feed_duration=feed_duration, log=log).start()
        return self._external_buttons

    def reset(self):
        self.hopper.down()
        self.house_light.on()



class Pi1(PiPanel):
    """Panel 1 — Rev D."""
    def __init__(self, **kwargs):
        super(Pi1, self).__init__(id=1, **kwargs)


PANELS = {
    "1": Pi1,
}

BEHAVIORS = ['pyoperant.behavior',
             'glab_behaviors',
             ]

DATAPATH = '/home/bird/opdat/'

DEFAULT_EMAIL = 'tgentner@ucsd.edu'

SMTP_CONFIG = {'mailhost': '192.168.1.100',
               'toaddrs': [DEFAULT_EMAIL],
               'fromaddr': 'bird@magpi.ucsd.edu',
               'subject': '[pyoperant notice] on %s' % socket.gethostname(),
               'credentials': None,
               'secure': None,
               }
