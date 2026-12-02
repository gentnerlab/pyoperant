# -*- coding: utf-8 -*-
"""
Tests for pyoperant.external_buttons (the button box's house-light and feeder
buttons on the Rev D front-panel DE-9) and the panel pieces it relies on:
LEDStripHouseLight.is_on and PiPanel.reward's feed lock. No hardware needed.
"""

import os
import sys
import threading
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for _name in ("pigpio", "pyaudio"):
    if _name not in sys.modules:
        try:
            __import__(_name)
        except ImportError:
            sys.modules[_name] = MagicMock()

from pyoperant import components, hwio
from pyoperant import external_buttons as eb
from pyoperant.external_buttons import ExternalButtons, manual_feed_duration


class FakeLight(object):
    def __init__(self, is_on=None):
        self.is_on = is_on
        self.calls = []

    def on(self):
        self.calls.append('on'); self.is_on = True

    def off(self):
        self.calls.append('off'); self.is_on = False


class FakeHopper(object):
    def __init__(self, up=False, error=None):
        self.up = up
        self.error = error
        self.feeds = []

    def check(self):
        return self.up

    def feed(self, dur=2.0):
        if self.error is not None:
            raise self.error
        self.feeds.append(dur)


class FakePanel(object):
    def __init__(self, **hopper_kwargs):
        self.house_light = FakeLight()
        self.hopper = FakeHopper(**hopper_kwargs)
        self.feed_lock = threading.Lock()


class Clock(object):
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make(panel=None, feed_duration=2.5):
    levels = {eb.LIGHT_GPIO: True, eb.FEED_GPIO: True}
    clock = Clock()
    panel = panel or FakePanel()
    btn = ExternalButtons(read_fn=lambda ch: levels[ch], panel=panel,
                          feed_duration=feed_duration, lockout=0.3,
                          log=MagicMock(), clock=clock)
    btn._start_feed = btn.feed_once          # run feeds synchronously in tests
    return btn, levels, clock, panel


class TestPressDetection(unittest.TestCase):
    def test_idle_lines_do_nothing(self):
        btn, levels, clock, panel = make()
        for _ in range(5):
            self.assertEqual(btn.step(), [])
        self.assertEqual(panel.house_light.calls, [])
        self.assertEqual(panel.hopper.feeds, [])

    def test_press_is_high_to_low_and_holding_does_not_repeat(self):
        btn, levels, clock, panel = make()
        levels[eb.LIGHT_GPIO] = False
        self.assertEqual(btn.step(), ['light'])
        clock.t += 1.0
        self.assertEqual(btn.step(), [])          # still held
        levels[eb.LIGHT_GPIO] = True
        clock.t += 1.0
        self.assertEqual(btn.step(), [])          # release is not a press

    def test_bounce_within_lockout_is_ignored(self):
        btn, levels, clock, panel = make()
        levels[eb.FEED_GPIO] = False
        self.assertEqual(btn.step(), ['feed'])
        levels[eb.FEED_GPIO] = True; clock.t += 0.05; btn.step()
        levels[eb.FEED_GPIO] = False; clock.t += 0.05
        self.assertEqual(btn.step(), [])           # 0.1 s after the press: bounce
        levels[eb.FEED_GPIO] = True; clock.t += 0.5; btn.step()
        levels[eb.FEED_GPIO] = False; clock.t += 0.05
        self.assertEqual(btn.step(), ['feed'])     # well after: a new press
        self.assertEqual(panel.hopper.feeds, [2.5, 2.5])

    def test_read_error_does_not_raise(self):
        btn, levels, clock, panel = make()
        btn.read_fn = MagicMock(side_effect=RuntimeError('pigpio gone'))
        self.assertEqual(btn.step(), [])


class TestHouseLight(unittest.TestCase):
    def test_toggles_from_last_state(self):
        btn, levels, clock, panel = make()
        def press():
            levels[eb.LIGHT_GPIO] = False; btn.step(); clock.t += 1.0
            levels[eb.LIGHT_GPIO] = True; btn.step(); clock.t += 1.0
        press()                       # state unknown: treated as on -> off
        press()                       # off -> on
        panel.house_light.off()       # the protocol switches it off
        press()                       # -> on
        self.assertEqual(panel.house_light.calls, ['off', 'on', 'off', 'on'])


class TestFeed(unittest.TestCase):
    def test_feeds_for_the_set_duration(self):
        btn, levels, clock, panel = make(feed_duration=3.0)
        self.assertTrue(btn.feed_once())
        self.assertEqual(panel.hopper.feeds, [3.0])
        self.assertFalse(panel.feed_lock.locked())

    def test_skipped_when_hopper_already_up(self):
        btn, levels, clock, panel = make(panel=FakePanel(up=True))
        self.assertFalse(btn.feed_once())
        self.assertEqual(panel.hopper.feeds, [])

    def test_skipped_when_another_feed_holds_the_lock(self):
        btn, levels, clock, panel = make()
        with panel.feed_lock:
            self.assertFalse(btn.feed_once())
        self.assertEqual(panel.hopper.feeds, [])

    def test_hopper_error_is_logged_not_raised(self):
        btn, levels, clock, panel = make(panel=FakePanel(error=components.HopperWontComeUpError()))
        self.assertFalse(btn.feed_once())
        self.assertTrue(btn.log.warning.called)
        self.assertFalse(panel.feed_lock.locked())

    def test_too_short_feed_is_logged_not_raised(self):
        btn, levels, clock, panel = make(panel=FakePanel(error=AssertionError('max_lag')))
        self.assertFalse(btn.feed_once())
        self.assertTrue(btn.log.warning.called)

    def test_press_runs_feed_in_a_thread(self):
        levels = {eb.LIGHT_GPIO: True, eb.FEED_GPIO: False}
        panel = FakePanel()
        btn = ExternalButtons(read_fn=lambda ch: levels[ch], panel=panel,
                              feed_duration=2.0, log=MagicMock(), clock=Clock())
        self.assertEqual(btn.step(), ['feed'])
        btn._feed_thread.join(1.0)
        self.assertEqual(panel.hopper.feeds, [2.0])


class TestManualFeedDuration(unittest.TestCase):
    def test_default_without_classes(self):
        self.assertEqual(manual_feed_duration({}), eb.DEFAULT_FEED_DURATION)
        self.assertEqual(manual_feed_duration(None), eb.DEFAULT_FEED_DURATION)

    def test_uniform_reward_value(self):
        p = {'classes': {'L': {'reward_value': 2.5}, 'R': {'reward_value': 2.5}}}
        self.assertEqual(manual_feed_duration(p), 2.5)

    def test_most_common_then_shorter(self):
        p = {'classes': {'a': {'reward_value': 3}, 'b': {'reward_value': 3}, 'c': {'reward_value': 2}}}
        self.assertEqual(manual_feed_duration(p), 3.0)
        p = {'classes': {'a': {'reward_value': 3}, 'b': {'reward_value': 2}}}
        self.assertEqual(manual_feed_duration(p), 2.0)

    def test_ignores_bad_values(self):
        p = {'classes': {'a': {'reward_value': 'x'}, 'b': {'reward_value': -1}, 'c': {}, 'd': 5}}
        self.assertEqual(manual_feed_duration(p), eb.DEFAULT_FEED_DURATION)


class FakeIface(object):
    def _config_write(self, channel, **kwargs):
        pass

    def _write_pwm(self, value, channel, **kwargs):
        return value


class TestLEDStripIsOn(unittest.TestCase):
    def test_tracks_last_command(self):
        iface = FakeIface()
        light = components.LEDStripHouseLight(
            lights=[hwio.PWMOutput(interface=iface, params={'channel': c}) for c in range(4)])
        self.assertIsNone(light.is_on)
        light.on(); self.assertTrue(light.is_on)
        light.off(); self.assertFalse(light.is_on)


class TestPanelRewardLock(unittest.TestCase):
    def test_reward_holds_feed_lock(self):
        from pyoperant import local_pi_revd
        seen = {}
        class Hop(object):
            def reward(self, value=2.0):
                seen['locked'] = fake.feed_lock.locked(); seen['value'] = value
                return 'event'
        class Fake(object):
            pass
        fake = Fake(); fake.feed_lock = threading.Lock(); fake.hopper = Hop()
        self.assertEqual(local_pi_revd.PiPanel.reward(fake, value=4.0), 'event')
        self.assertEqual(seen, {'locked': True, 'value': 4.0})
        self.assertFalse(fake.feed_lock.locked())


if __name__ == '__main__':
    unittest.main()
