# -*- coding: utf-8 -*-
"""
Tier 2: instantiate each pyoperant/behavior/*.py Behavior class from its
real example_configs/*.json and step it through some real usage, with
hardware replaced by tests/fixtures.py's FakePanel. Catches logic-level
bugs Tier 0 (syntax) and Tier 1 (import) can't -- e.g. file modes,
signature mismatches between call sites -- by actually exercising __init__
and the trial state machine, not just loading the module.

Mirrors py-behaviors' tests/test_instantiate.py. TwoAltChoiceExp and
ThreeACMatchingExp share that file's approach (bypass session_main()'s
full scheduling loop, call new_trial()/run_trial() directly). Lights
doesn't fit that pattern (no trial concept of its own beyond BaseExp's
defaults), so it gets its own, simpler test.

PlacePrefExp24hr isn't covered here yet -- open_all_perches() used to call
utils.Visit(), which doesn't exist anywhere in pyoperant.utils, so the
class could never get past its first beam-break; that's now fixed (it
uses the class's own local Visit() instead), but Tier 2 coverage hasn't
been built. PlacePrefExp (the non-24hr version) has been removed --
confirmed superseded by PlacePrefExp24hr, not something to migrate.
"""

import json
import logging
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIGS_DIR = os.path.join(REPO_ROOT, "example_configs")

if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# place_pref.py/place_pref_24hr.py import serial unconditionally at module
# level (real Arduino connection for speaker switching) -- not installed on
# a dev machine. Stub it before importing pyoperant.behavior, which eagerly
# imports both via __init__.py.
if "serial" not in sys.modules:
    try:
        import serial  # noqa: F401
    except ImportError:
        sys.modules["serial"] = MagicMock()

# lights.py's song_recording path lazily imports pyoperant.song_recording,
# whose capture-layer modules import pyaudio for format constants (see
# pyoperant.song_recording._pcm) -- not installed on a dev machine either.
if "pyaudio" not in sys.modules:
    try:
        import pyaudio  # noqa: F401
    except ImportError:
        sys.modules["pyaudio"] = MagicMock()

# local_pi_revd.py's raspi_gpio_ interface imports pigpio unconditionally
# (real Rev D hardware) -- not installed on a dev machine either.
if "pigpio" not in sys.modules:
    try:
        import pigpio  # noqa: F401
    except ImportError:
        sys.modules["pigpio"] = MagicMock()

from fixtures import (  # noqa: E402
    FakePanel,
    prepare_experiment_dirs,
    make_dummy_wavs_for_stims,
    make_dummy_wavs_for_config_stims,
)

from pyoperant.behavior import (  # noqa: E402
    TwoAltChoiceExp,
    Lights,
    ThreeACMatchingExp,
)
from pyoperant import utils  # noqa: E402


def _load_config(name):
    with open(os.path.join(CONFIGS_DIR, name + ".json")) as f:
        config = json.load(f)
    config.pop("comments", None)
    if "email" in config.get("log_handlers", []):
        config["log_handlers"] = [h for h in config["log_handlers"] if h != "email"]
    return config


class TestTwoAltChoiceFamily(unittest.TestCase):
    """TwoAltChoiceExp and ThreeACMatchingExp both drive real trials via
    new_trial()/run_trial(), same primitives session_main() itself uses,
    just without the outer scheduling loop (which depends on real
    light-schedule/time-of-day checks via ephem)."""

    def _run(self, cls, config_name):
        config = _load_config(config_name)
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            make_dummy_wavs_for_config_stims(config)
            panel = FakePanel()

            with patch("pyoperant.utils.wait"):
                exp = cls(panel=panel, **config)
                make_dummy_wavs_for_stims(exp.parameters)
                exp.check_session_schedule = lambda: True
                exp.init_summary()
                exp.session_pre()
                exp.trials = []
                exp.do_correction = False
                exp.session_id += 1

                conditions = (
                    exp.parameters.get("block_design", {})
                    .get("blocks", {})
                    .get("default", {})
                    .get("conditions", [])
                )
                if not conditions:
                    conditions = [{"class": k} for k in list(exp.parameters["classes"])[:2]]
                for cond in conditions[:2]:
                    exp.new_trial(cond)
                    exp.run_trial()
            return exp

    def test_TwoAltChoiceExp(self):
        try:
            self._run(TwoAltChoiceExp, "TwoAltChoiceExp")
        except Exception as e:
            self.fail("TwoAltChoiceExp fails to instantiate/run: {}: {}".format(
                type(e).__name__, e))

    def test_ThreeACMatchingExp(self):
        try:
            self._run(ThreeACMatchingExp, "ThreeACMatchingExp")
        except Exception as e:
            self.fail("ThreeACMatchingExp fails to instantiate/run: {}: {}".format(
                type(e).__name__, e))


class TestLights(unittest.TestCase):
    """Lights has no trial/session concept of its own beyond BaseExp's
    defaults -- just confirm it constructs and panel_reset() works."""

    def test_Lights(self):
        config = _load_config("Lights")
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            panel = FakePanel()
            try:
                exp = Lights(panel=panel, **config)
                exp.panel_reset()
            except Exception as e:
                self.fail("Lights fails to instantiate/run: {}: {}".format(
                    type(e).__name__, e))
            self.assertEqual(panel.reset_calls, 1)

    def test_panel_hw_id_preferred_name_is_mirrored_to_legacy_key(self):
        """New-style config using panel_hw_id must also populate the old
        panel_name key -- protects any code (including glab_behaviors, a
        private repo not auditable from here) still reading the old name
        directly, per base.py's BaseExp.__init__."""
        config = _load_config("Lights")
        config.pop("panel_name", None)
        config["panel_hw_id"] = "1"
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            exp = Lights(panel=FakePanel(), **config)
        self.assertEqual(exp.parameters["panel_hw_id"], "1")
        self.assertEqual(exp.parameters["panel_name"], "1")

    def test_legacy_panel_name_still_works_and_is_mirrored_forward(self):
        """An existing, already-deployed config.json using the old
        panel_name key must keep working unchanged, AND populate the new
        panel_hw_id key too, so newly-updated code reading the preferred
        name still finds a value from an old config. Sets panel_name
        explicitly rather than relying on example_configs/Lights.json
        still using it -- that file is migrated to panel_hw_id (see the
        "preferred" test above), so this needs its own legacy-shaped
        config to actually exercise the old path."""
        config = _load_config("Lights")
        config.pop("panel_hw_id", None)
        config["panel_name"] = "1"
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            exp = Lights(panel=FakePanel(), **config)
        self.assertEqual(exp.parameters["panel_name"], "1")
        self.assertEqual(exp.parameters["panel_hw_id"], "1")

    def test_panel_hw_id_takes_precedence_when_both_given(self):
        """Not a configuration anyone should actually write, but the
        precedence needs to be defined and correct if it happens (e.g. a
        half-migrated config)."""
        config = _load_config("Lights")
        config["panel_name"] = "1"
        config["panel_hw_id"] = "2"
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            exp = Lights(panel=FakePanel(), **config)
        self.assertEqual(exp.parameters["panel_hw_id"], "2")
        self.assertEqual(exp.parameters["panel_name"], "2")

    def test_Lights_free_food_during_idle(self):
        """free_food_schedule should trigger the free-food state directly
        from _run_idle, without needing check_session_schedule() -- see
        lights.py's _run_idle override.

        Note: doesn't drive exp._free_food() itself -- with an always-on
        schedule its inner wait/food/checker loop (base.py) never exits,
        by design (it's meant to keep cycling for as long as the schedule
        window is open). deliver_free_food() is the actual reward-delivery
        primitive that loop calls each pass, so exercise that directly."""
        config = _load_config("Lights")
        config["free_food_schedule"] = [["00:00", "23:59"]]
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            panel = FakePanel()
            exp = Lights(panel=panel, **config)
            self.assertEqual(exp._run_idle(), 'free_food_block')

            exp.deliver_free_food(10, 'checker')()
            self.assertEqual(panel.reward_calls, [10])

    def test_Lights_free_food_servo_continuous(self):
        """Servo hopper: _free_food should raise once, hold while the
        schedule stays open, then lower once -- not cycle like the
        solenoid path does."""
        config = _load_config("Lights")
        config["free_food_schedule"] = [["00:00", "23:59"]]
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            panel = FakePanel(hopper_actuator="servo")
            exp = Lights(panel=panel, **config)

            with patch("pyoperant.utils.wait"), \
                 patch.object(exp, "_check_free_food_block", side_effect=[True, False]):
                self.assertEqual(exp._free_food(), 'idle')

            self.assertEqual(panel.hopper.calls, ["up", "down"])

    def test_Lights_free_food_solenoid_cycles(self):
        """Solenoid hopper: _free_food should fall through to BaseExp's
        existing cycling behavior (feed via panel.reward each pass)
        unchanged -- the hopper is never held continuously up."""
        config = _load_config("Lights")
        config["free_food_schedule"] = [["00:00", "23:59"]]
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            panel = FakePanel(hopper_actuator="solenoid")
            exp = Lights(panel=panel, **config)

            with patch("pyoperant.utils.wait"), \
                 patch("pyoperant.utils.check_time", return_value=False):
                self.assertEqual(exp._free_food(), 'idle')

            self.assertEqual(panel.reward_calls, [10])
            self.assertEqual(panel.hopper.calls, [])

    def test_Lights_recording_enabled_routes_to_session(self):
        """song_recording.enabled=True should route _run_idle into the
        normal BaseExp session state (session_pre/main/post), where the
        monitor thread lives -- see lights.py's _run_idle override. This
        is the fix for the bug where _run_idle could never reach 'session'
        for Lights at all (neither the free-food override nor, before it,
        BaseExp's own check_session_schedule()-gated branch, since Lights
        never overrides check_session_schedule). Lights.json's own default
        free_food_schedule is always-on (see e50aff6), so it's cleared here
        -- otherwise free food would take priority and mask this branch;
        that interaction is covered separately below."""
        config = _load_config("Lights")
        config.pop("free_food_schedule", None)
        config["song_recording"] = {"enabled": True}
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            panel = FakePanel()
            exp = Lights(panel=panel, **config)
            self.assertEqual(exp._run_idle(), 'session')

    def test_Lights_recording_disabled_stays_idle(self):
        """Without song_recording in config, _run_idle must behave exactly
        as before -- zero regression for existing non-recording Lights
        boxes. Lights.json's own default free_food_schedule is always-on
        (see e50aff6), so it's cleared here to isolate the branch under
        test; that interaction is covered separately below."""
        config = _load_config("Lights")
        config.pop("free_food_schedule", None)
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            panel = FakePanel()
            exp = Lights(panel=panel, **config)
            with patch("pyoperant.utils.wait"):
                self.assertEqual(exp._run_idle(), 'idle')

    def test_Lights_recording_takes_priority_over_free_food_at_idle(self):
        """With recording on, _run_idle goes to 'session' even inside a
        free-food window -- session_main runs the window itself, so the
        recorder keeps running through it."""
        config = _load_config("Lights")
        config["free_food_schedule"] = [["00:00", "23:59"]]
        config["song_recording"] = {"enabled": True}
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            panel = FakePanel()
            exp = Lights(panel=panel, **config)
            self.assertEqual(exp._run_idle(), 'session')

    def test_Lights_free_food_still_wins_without_recording(self):
        """Without song_recording, a free-food window still routes idle to
        'free_food_block' exactly as before."""
        config = _load_config("Lights")
        config["free_food_schedule"] = [["00:00", "23:59"]]
        config.pop("song_recording", None)
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            exp = Lights(panel=FakePanel(), **config)
            self.assertEqual(exp._run_idle(), 'free_food_block')

    def _recording_exp(self, tmp_dir, actuator="servo"):
        config = _load_config("Lights")
        config["free_food_schedule"] = [["00:00", "23:59"]]
        config["song_recording"] = {"enabled": True}
        config = prepare_experiment_dirs(config, tmp_dir)
        panel = FakePanel(hopper_actuator=actuator)
        return Lights(panel=panel, **config), panel

    def test_Lights_session_main_runs_servo_free_food_window(self):
        """A window opening mid-session: hopper goes up once, down once
        when it closes, and session_main stays in 'main' (no session_post,
        so the monitor is never stopped)."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            exp, panel = self._recording_exp(tmp_dir, "servo")
            with patch("pyoperant.utils.wait"), \
                 patch.object(exp, "check_light_schedule", return_value=True), \
                 patch.object(exp, "_stop_monitor") as stop, \
                 patch.object(exp, "_check_free_food_block",
                              side_effect=[False, True, True, False, False]):
                self.assertEqual(exp.session_main(), 'main')  # no window
                self.assertEqual(panel.hopper.calls, [])
                self.assertEqual(exp.session_main(), 'main')  # window opens+closes
                self.assertEqual(panel.hopper.calls, ["up", "down"])
                self.assertEqual(exp.session_main(), 'main')  # no window again
                self.assertEqual(panel.hopper.calls, ["up", "down"])
                stop.assert_not_called()

    def test_Lights_session_main_solenoid_uses_base_cycling(self):
        """Solenoid hopper in a recording session goes through BaseExp's
        cycling free food (panel.reward), never holding the hopper up."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            exp, panel = self._recording_exp(tmp_dir, "solenoid")
            with patch("pyoperant.utils.wait"), \
                 patch.object(exp, "check_light_schedule", return_value=True), \
                 patch.object(exp, "_check_free_food_block", return_value=True), \
                 patch("pyoperant.utils.check_time", return_value=False):
                self.assertEqual(exp.session_main(), 'main')
            self.assertEqual(panel.reward_calls, [10])
            self.assertEqual(panel.hopper.calls, [])

    def test_Lights_session_main_lights_off_skips_free_food(self):
        """At lights-off session_main returns 'post' without starting a
        window -- same light-first precedence as _run_idle."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            exp, panel = self._recording_exp(tmp_dir, "servo")
            with patch("pyoperant.utils.wait"), \
                 patch.object(exp, "check_light_schedule", return_value=False), \
                 patch.object(exp, "_check_free_food_block", return_value=True):
                self.assertEqual(exp.session_main(), 'post')
            self.assertEqual(panel.hopper.calls, [])

    def test_Lights_session_main_hopper_wont_come_up_keeps_session(self):
        """HopperWontComeUpError is logged by _free_food_continuous;
        session_main stays in 'main' (retry next poll), recording intact."""
        from pyoperant import components
        with tempfile.TemporaryDirectory() as tmp_dir:
            exp, panel = self._recording_exp(tmp_dir, "servo")
            with patch("pyoperant.utils.wait"), \
                 patch.object(exp, "check_light_schedule", return_value=True), \
                 patch.object(exp, "_check_free_food_block", return_value=True), \
                 patch.object(panel.hopper, "up",
                              side_effect=components.HopperWontComeUpError):
                self.assertEqual(exp.session_main(), 'main')
            self.assertEqual(panel.hopper.calls, [])

    def test_Lights_session_pre_skips_gracefully_without_microphone(self):
        """FakePanel has no .microphone -- session_pre() (building the
        detection pipeline and starting the monitor thread) must degrade
        gracefully, not crash: Lights has to keep controlling the light
        schedule regardless of whether a panel even has a mic configured
        (e.g. a Rev C board, or any panel where song_recording just isn't
        wired up yet)."""
        config = _load_config("Lights")
        config["song_recording"] = {"enabled": True}
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            panel = FakePanel()
            self.assertFalse(hasattr(panel, "microphone"))
            exp = Lights(panel=panel, **config)
            try:
                self.assertEqual(exp.session_pre(), 'main')
            except Exception as e:
                self.fail("session_pre() should degrade gracefully without "
                          "a microphone, not raise: {}: {}".format(
                              type(e).__name__, e))
            self.assertIsNone(exp._monitor_thread)

            try:
                self.assertIsNone(exp.session_post())
            except Exception as e:
                self.fail("session_post() should be a no-op when the "
                          "monitor thread never started: {}: {}".format(
                              type(e).__name__, e))

    def test_pipeline_sample_rate_derives_from_real_microphone(self):
        """The actual fix (see project_vocal_recorder memory's
        "Sample-rate consistency" note): the detection pipeline's sample
        rate must come from the panel's real microphone
        (hwio.AudioInput.sample_rate), not a second, independently
        configured value that could silently drift from it. config.json
        deliberately carries NO explicit override here, so a value other
        than the mic's would only be reachable via the old hardcoded-48000
        default -- proving the mic, not the default, is what's used."""
        config = _load_config("Lights")
        config["song_recording"] = {"enabled": True}
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            panel = FakePanel()
            panel.microphone = SimpleNamespace(sample_rate=44100)  # != 48000 default
            exp = Lights(panel=panel, **config)
            self.assertEqual(exp._pipeline_sample_rate(), 44100)
            exp._build_pipeline()
            self.assertEqual(exp._extractor.sample_rate, 44100)

    def test_pipeline_sample_rate_falls_back_to_config_without_microphone(self):
        """No real microphone (e.g. FakePanel, or a Rev C board) -- the
        config.json override, or the 48000 default, must still work as a
        valid manual fallback, not silently break or crash."""
        config = _load_config("Lights")
        config["song_recording"] = {
            "enabled": True,
            "monitor": {"sample_rate": 44100},
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            panel = FakePanel()
            self.assertFalse(hasattr(panel, "microphone"))
            exp = Lights(panel=panel, **config)
            self.assertEqual(exp._pipeline_sample_rate(), 44100)

    _MIC_CAL_FIXTURE = (
        '"Sens Factor =-1.500dB, SERNO: 1234567"\n'
        '"Auto-generated 90-degree calibration file"\n'
        "500.0\t0.0\n1000.0\t0.0\n2000.0\t6.0\n4000.0\t-3.0\n8000.0\t0.0\n16000.0\t0.0\n"
    )

    def test_mic_calibration_loads_when_serial_matches(self):
        """A synced calibration file whose own header serial matches this
        box's panel_config.json mic_serial loads cleanly, no warning."""
        config = _load_config("Lights")
        config["song_recording"] = {"enabled": True}
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            cal_path = os.path.join(tmp_dir, "mic_cal.txt")
            with open(cal_path, "w") as f:
                f.write(self._MIC_CAL_FIXTURE)
            config["song_recording"]["monitor"] = {"mic_cal_path": cal_path}
            panel = FakePanel()
            panel.mic_serial = "1234567"  # matches the fixture's own SERNO
            exp = Lights(panel=panel, **config)
            with patch.object(exp.log, "warning") as mock_warning:
                exp._build_pipeline()
            self.assertIsNotNone(exp._mic_calibration)
            self.assertEqual(exp._mic_calibration.serial, "1234567")
            mock_warning.assert_not_called()

    def test_mic_calibration_warns_on_serial_mismatch(self):
        """The real safety check this feature exists for: if
        panel_config.json's mic_serial disagrees with the actually-synced
        calibration file's own header, that's a stale sync (e.g. the mic
        was physically swapped without updating panel_config.json) --
        must warn loudly, not silently log the wrong unit's correction
        curve as if it were correct."""
        config = _load_config("Lights")
        config["song_recording"] = {"enabled": True}
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            cal_path = os.path.join(tmp_dir, "mic_cal.txt")
            with open(cal_path, "w") as f:
                f.write(self._MIC_CAL_FIXTURE)
            config["song_recording"]["monitor"] = {"mic_cal_path": cal_path}
            panel = FakePanel()
            panel.mic_serial = "9999999"  # deliberately does NOT match the fixture's 1234567
            exp = Lights(panel=panel, **config)
            with self.assertLogs(exp.log, level="WARNING") as log_ctx:
                exp._build_pipeline()
            self.assertTrue(any("mismatch" in m.lower() or "wrong" in m.lower()
                                 for m in log_ctx.output))
            # Still loads it (degraded, not blocked) -- a human needs the
            # WARNING to act on, but a stale calibration shouldn't disable
            # recording entirely.
            self.assertIsNotNone(exp._mic_calibration)

    def test_mic_calibration_none_without_synced_file(self):
        """No calibration file synced yet for this box -- degrades
        gracefully (None, no crash), same pattern as a missing
        noise_model.npz."""
        config = _load_config("Lights")
        config["song_recording"] = {"enabled": True}
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            config["song_recording"]["monitor"] = {
                "mic_cal_path": os.path.join(tmp_dir, "does_not_exist.txt")
            }
            panel = FakePanel()
            exp = Lights(panel=panel, **config)
            exp._build_pipeline()
            self.assertIsNone(exp._mic_calibration)

    def test_emergency_shutdown_noop_without_monitor(self):
        """emergency_shutdown() (called from scripts/behave's SIGTERM/
        SIGINT handler -- see its module docstring) must be a safe no-op
        when the monitor was never started, same as session_post() above --
        it can fire from ANY state, including before session_pre() ever
        ran."""
        config = _load_config("Lights")
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            panel = FakePanel()
            exp = Lights(panel=panel, **config)
            try:
                exp.emergency_shutdown()
            except Exception as e:
                self.fail("emergency_shutdown() should be a no-op when the "
                          "monitor thread never started: {}: {}".format(
                              type(e).__name__, e))

    def test_emergency_shutdown_stops_running_monitor(self):
        """The actual fix: emergency_shutdown() must stop a LIVE monitor
        thread, not just no-op -- this is what a bare sys.exit() from the
        old clean() handler skipped entirely (daemon thread, no chance to
        run its own cleanup), which is what let a killed process leave the
        USB-audio device wedged (see project_vocal_recorder memory,
        2026-09-10). Delegates to _stop_monitor(), already exercised by
        session_post() elsewhere -- just confirm emergency_shutdown()
        actually calls it."""
        config = _load_config("Lights")
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = prepare_experiment_dirs(config, tmp_dir)
            panel = FakePanel()
            exp = Lights(panel=panel, **config)
            with patch.object(exp, "_stop_monitor") as mock_stop:
                exp.emergency_shutdown()
            mock_stop.assert_called_once()


class TestResolvePanelHwId(unittest.TestCase):
    """utils.resolve_panel_hw_id() picks which PANELS[...] key a run
    controls -- see its docstring for the panel/host naming history this
    is untangling. PANELS is always a single-entry {"1": ...} dict on a
    real board; a two-entry fake here is enough to exercise every branch
    without needing real hardware classes."""

    PANELS = {"1": object(), "2": object()}

    def test_cli_value_wins_even_if_config_disagrees(self):
        resolved = utils.resolve_panel_hw_id("2", "1", self.PANELS)
        self.assertEqual(resolved, "2")

    def test_cli_value_missing_falls_back_to_config(self):
        resolved = utils.resolve_panel_hw_id(None, "2", self.PANELS)
        self.assertEqual(resolved, "2")

    def test_both_missing_falls_back_to_default(self):
        resolved = utils.resolve_panel_hw_id(None, None, self.PANELS)
        self.assertEqual(resolved, utils.DEFAULT_PANEL_HW_ID)

    def test_invalid_config_value_falls_back_to_default_not_crash(self):
        """The real bug this is fixing: some fleet config.json files have
        the box's own hostname (e.g. "Magpi11") sitting in panel_hw_id
        instead of "1" -- a stale value like that must not crash an
        unattended, cron-driven box."""
        resolved = utils.resolve_panel_hw_id(None, "Magpi11", self.PANELS)
        self.assertEqual(resolved, utils.DEFAULT_PANEL_HW_ID)

    def test_invalid_config_value_logs_a_warning(self):
        logger = MagicMock()
        utils.resolve_panel_hw_id(None, "Magpi11", self.PANELS, logger=logger)
        logger.warning.assert_called_once()

    def test_invalid_cli_value_raises_clearly(self):
        """Unlike a bad config value, an explicit CLI override is a
        direct user request -- a typo there should raise immediately and
        legibly, not be silently replaced."""
        with self.assertRaises(KeyError):
            utils.resolve_panel_hw_id("nonexistent", None, self.PANELS)

    def test_default_itself_must_be_a_valid_panel(self):
        with self.assertRaises(KeyError):
            utils.resolve_panel_hw_id(None, None, self.PANELS, default="nonexistent")


class TestCheckCmdlineParamsPanelSafety(unittest.TestCase):
    """check_cmdline_params()'s box-number check used to call
    digits_only(panel_hw_id) unconditionally, which raises a bare
    TypeError/ValueError if panel_hw_id is missing or non-numeric (e.g. a
    fleet config.json with a hostname in that field). This is a safety
    check only -- no change to what counts as a match, just no crash."""

    def test_missing_panel_hw_id_fails_clearly_not_crash(self):
        result = utils.check_cmdline_params(
            {"subject": "B1"}, {"box": 1, "subj": "B1"}
        )
        self.assertFalse(result)

    def test_non_numeric_panel_hw_id_fails_clearly_not_crash(self):
        result = utils.check_cmdline_params(
            {"subject": "B1", "panel_hw_id": "Magpi11"}, {"box": 1, "subj": "B1"}
        )
        self.assertFalse(result)

    def test_matching_numeric_panel_hw_id_still_passes(self):
        result = utils.check_cmdline_params(
            {"subject": "B1", "panel_hw_id": "1"}, {"box": 1, "subj": "B1"}
        )
        self.assertTrue(result)

    def test_box_not_in_cmd_line_skips_check_as_before(self):
        result = utils.check_cmdline_params(
            {"subject": "B1"}, {"subj": "B1"}
        )
        self.assertTrue(result)


class TestRevDCueChannels(unittest.TestCase):
    """The Rev D board wires the RGB cue to the lights PCA9685's outputs
    11 (red), 12 (green) and 13 (blue), through R22/R23/R39 (Rev D
    netlist); 14 and 15 are not connected. Rev C had the cue on 13-15,
    and local_pi_revd.py kept those numbers until December 2026, so on
    Rev D "red" lit the blue LED and green/blue did nothing."""

    def test_cue_uses_pca9685_outputs_11_12_13(self):
        import pyoperant.local_pi_revd as local_pi_revd
        with patch.object(local_pi_revd.raspi_gpio_, "RaspberryPiInterface"), \
             patch.object(local_pi_revd.pyaudio_, "PyAudioInterface"):
            panel = local_pi_revd.Pi1()
        channels = [led.params['channel'] for led in
                    (panel.cue._red, panel.cue._green, panel.cue._blue)]
        self.assertEqual(channels, [11, 12, 13])

    def test_unconnected_outputs_are_not_used(self):
        import pyoperant.local_pi_revd as local_pi_revd
        self.assertNotIn(14, local_pi_revd.PWM_OUTPUTS)
        self.assertNotIn(15, local_pi_revd.PWM_OUTPUTS)


class TestPiPanelHopperCalibration(unittest.TestCase):
    """Rev D's hopper servo up_angle/down_angle used to be hardcoded in
    PiPanel.__init__, requiring a permanent, uncommitted per-box edit to
    local_pi_revd.py for any panel whose hopper needed different values --
    which then blocked that box from ever git-pulling pyoperant updates
    again (a dirty file makes update_fleet_code.py skip the whole repo).
    Now overridable via hopper_up_angle/hopper_down_angle -- see
    TestLoadPanelConfig below for where those values actually come from
    (this box's panel_config.json, not a subject's config.json, since
    hardware calibration belongs to the box, not whichever bird is
    currently assigned to it). This class only tests that PiPanel itself
    accepts and uses the kwargs correctly, regardless of their source.
    Patches out the real hardware interfaces entirely (not just pigpio/
    pyaudio) so this test exercises only the kwarg plumbing, not real
    PCA9685/PortAudio setup."""

    def _make_panel(self, panel_cls, **kwargs):
        import pyoperant.local_pi_revd as local_pi_revd
        with patch.object(local_pi_revd.raspi_gpio_, "RaspberryPiInterface"), \
             patch.object(local_pi_revd.pyaudio_, "PyAudioInterface"):
            return panel_cls(**kwargs)

    def test_defaults_match_the_previous_hardcoded_values(self):
        from pyoperant.local_pi_revd import Pi1
        panel = self._make_panel(Pi1)
        self.assertEqual(panel.hopper.up_angle, 45)
        self.assertEqual(panel.hopper.down_angle, 10)

    def test_config_supplied_values_override_the_defaults(self):
        from pyoperant.local_pi_revd import Pi1
        panel = self._make_panel(Pi1, hopper_up_angle=47.0, hopper_down_angle=17.0)
        self.assertEqual(panel.hopper.up_angle, 47.0)
        self.assertEqual(panel.hopper.down_angle, 17.0)

    def test_release_defaults_off_and_can_be_enabled(self):
        from pyoperant.local_pi_revd import Pi1
        self.assertFalse(self._make_panel(Pi1).hopper.release)
        self.assertTrue(self._make_panel(Pi1, hopper_release=True).hopper.release)


class TestPanelConfigKeys(unittest.TestCase):
    """Both entry points forward utils.PANEL_CONFIG_KEYS to PiPanel; every
    key must be a real PiPanel kwarg, and scripts/behave (the real launch
    path) must use the shared list rather than its own copy."""

    def test_every_key_is_a_pipanel_kwarg(self):
        import inspect
        from pyoperant import utils
        from pyoperant.local_pi_revd import PiPanel
        params = inspect.signature(PiPanel.__init__).parameters
        for k in utils.PANEL_CONFIG_KEYS:
            self.assertIn(k, params)
        self.assertIn('hopper_release', utils.PANEL_CONFIG_KEYS)

    def test_entry_points_use_the_shared_list(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for rel in ('scripts/behave', 'pyoperant/behavior/three_ac_matching.py'):
            with open(os.path.join(root, rel)) as f:
                self.assertIn('PANEL_CONFIG_KEYS', f.read(), rel)


class TestLoadPanelConfig(unittest.TestCase):
    """utils.load_panel_config() reads this box's own panel_config.json --
    written by scripts/tune_servo.py, holding hardware calibration that
    belongs to the physical box (e.g. hopper servo angles), not to
    whichever subject is currently assigned to it. Must never raise: a
    missing or corrupt calibration file should fall back to PiPanel's own
    hardcoded defaults, not crash the whole experiment."""

    def test_missing_file_returns_empty_dict(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            result = utils.load_panel_config(os.path.join(tmp_dir, "panel_config.json"))
        self.assertEqual(result, {})

    def test_reads_real_values(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = os.path.join(tmp_dir, "panel_config.json")
            with open(path, "w") as f:
                json.dump({"hopper_up_angle": 47.0, "hopper_down_angle": 17.0}, f)
            result = utils.load_panel_config(path)
        self.assertEqual(result["hopper_up_angle"], 47.0)
        self.assertEqual(result["hopper_down_angle"], 17.0)

    def test_corrupt_file_returns_empty_dict_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = os.path.join(tmp_dir, "panel_config.json")
            with open(path, "w") as f:
                f.write("{not valid json")
            result = utils.load_panel_config(path)
        self.assertEqual(result, {})


class TestEmailOccurrenceFilter(unittest.TestCase):
    """_EmailOccurrenceFilter (base.py) -- real gap found and fixed
    2026-09-21: a one-shot ERROR/RESOLVED pair from the same (module,
    funcName, levelno) key (e.g. song_recording.monitor's device-loss
    ERROR + its RESOLVED WARNING follow-up) can never reach
    EMAIL_OCCURRENCE_THRESHOLD within one process's lifetime, so it was
    silently never emailing anyone despite code comments claiming it
    would. No test coverage existed for this filter at all before now."""

    def _make_record(self, module, func_name, levelno, msg):
        record = logging.LogRecord(module, levelno, "x.py", 1, msg, None, None)
        record.module = module
        record.funcName = func_name
        return record

    def test_one_shot_error_from_exempt_func_reaches_email_immediately(self):
        from pyoperant.behavior.base import _EmailOccurrenceFilter
        f = _EmailOccurrenceFilter()
        rec = self._make_record("monitor", "_open_stream_with_retry", logging.ERROR,
                                 "Could not open audio device at startup")
        self.assertTrue(f.filter(rec))

    def test_giveup_error_from_same_func_also_reaches_email_immediately(self):
        # Regression check for the exact scenario that motivated this fix:
        # first-failure ERROR then a SECOND ERROR (give-up) from the same
        # (module, funcName) -- both must pass, not just the first, since
        # under the old plain occurrence-count filter neither ever would
        # have (2 occurrences never reaches threshold=3).
        from pyoperant.behavior.base import _EmailOccurrenceFilter
        f = _EmailOccurrenceFilter()
        rec1 = self._make_record("monitor", "_open_stream_with_retry", logging.ERROR,
                                  "Could not open audio device at startup")
        rec2 = self._make_record("monitor", "_open_stream_with_retry", logging.ERROR,
                                  "Giving up on in-process retry")
        self.assertTrue(f.filter(rec1))
        self.assertTrue(f.filter(rec2))

    def test_resolved_warning_from_exempt_func_reaches_email_immediately(self):
        from pyoperant.behavior.base import _EmailOccurrenceFilter
        f = _EmailOccurrenceFilter()
        rec = self._make_record("monitor", "_on_chunk_received", logging.WARNING,
                                 "RESOLVED: audio device recovered -- resuming normal monitoring.")
        self.assertTrue(f.filter(rec))

    def test_routine_retry_warning_from_exempt_func_still_throttled(self):
        # The narrower fix deliberately does NOT exempt every record from
        # these functions -- only ERROR and RESOLVED-tagged ones. A
        # legitimately-repeating "still retrying" WARNING (no RESOLVED tag)
        # must stay subject to the normal occurrence threshold, or a long
        # mid-session outage with no give-up-and-exit could email once per
        # backoff cycle indefinitely.
        from pyoperant.behavior.base import _EmailOccurrenceFilter
        f = _EmailOccurrenceFilter()
        rec = self._make_record("monitor", "_check_device_health", logging.WARNING,
                                 "Reconnect attempt failed; retrying in 30.0s.")
        self.assertFalse(f.filter(rec))   # occurrence 1
        self.assertFalse(f.filter(rec))   # occurrence 2
        self.assertTrue(f.filter(rec))    # occurrence 3 -- threshold reached normally

    def test_non_exempt_func_unaffected_by_this_change(self):
        # A completely unrelated call site (not in the new exemption set)
        # keeps the original plain occurrence-threshold behavior.
        from pyoperant.behavior.base import _EmailOccurrenceFilter
        f = _EmailOccurrenceFilter()
        rec = self._make_record("some_other_module", "some_func", logging.ERROR,
                                 "unrelated one-off error")
        self.assertFalse(f.filter(rec))
        self.assertFalse(f.filter(rec))
        self.assertTrue(f.filter(rec))


if __name__ == "__main__":
    unittest.main()
