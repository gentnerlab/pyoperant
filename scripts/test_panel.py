#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
test_panel.py -- Run the full panel component test for a Magpi panel.

Detects the board revision from /etc/magpi_revision and loads the correct
panel configuration, with this box's own settings from panel_config.json
(hopper angles, hopper_release), the same way scripts/behave does, so the
hopper is tested at the angles the box really uses. Runs an autonomous pass
followed by interactive user confirmation for each component.

Usage:
    python test_panel.py [panel_id]

    panel_id defaults to 1 if not specified.

Requirements:
    - pigpiod must be running (it is a service: sudo systemctl start pigpiod)
    - /etc/magpi_revision must contain 'revc' or 'revd'
    - Run from the pyoperant repo root, or ensure pyoperant is on PYTHONPATH
"""

import os
import sys

REVISION_FILE = '/etc/magpi_revision'

def load_panels():
    try:
        with open(REVISION_FILE, 'r') as f:
            revision = f.read().strip().lower()
    except IOError:
        print("ERROR: Cannot read %s." % REVISION_FILE)
        print("Set it with: echo 'revd' | sudo tee %s" % REVISION_FILE)
        sys.exit(1)

    if revision == 'revd':
        from pyoperant.local_pi_revd import PANELS
    elif revision == 'revc':
        from pyoperant.local_pi_revc import PANELS
    else:
        print("ERROR: Unknown board revision '%s' in %s. Expected 'revc' or 'revd'." % (revision, REVISION_FILE))
        sys.exit(1)

    print("Board revision: %s" % revision)
    return PANELS

def load_panel_kwargs():
    """This box's panel_config.json settings, as PiPanel keyword arguments
    (the same keys scripts/behave forwards). Returns {} if there is no file."""
    from pyoperant.utils import load_panel_config, PANEL_CONFIG_KEYS, PANEL_CONFIG_PATH
    panel_config = load_panel_config(PANEL_CONFIG_PATH)
    if not panel_config and os.path.isfile(PANEL_CONFIG_PATH):
        print("WARNING: could not read %s (is it valid JSON?); testing with the "
              "built-in defaults." % PANEL_CONFIG_PATH)
    kwargs = {k: panel_config[k] for k in PANEL_CONFIG_KEYS if k in panel_config}
    if kwargs:
        print("Using %s: %s" % (PANEL_CONFIG_PATH,
              ', '.join('%s=%s' % (k, v) for k, v in sorted(kwargs.items()))))
    return kwargs

def main():
    panel_id = int(sys.argv[1]) if len(sys.argv) > 1 else 1

    try:
        PANELS = load_panels()
    except ImportError:
        print("ERROR: pyoperant not found. Run from the repo root or install with: pip install -e .")
        sys.exit(1)

    if str(panel_id) not in PANELS:
        print("ERROR: panel %d not found. Available panels: %s" % (panel_id, ', '.join(PANELS.keys())))
        sys.exit(1)

    print("Initialising panel %d..." % panel_id)
    try:
        panel = PANELS[str(panel_id)](**load_panel_kwargs())
    except Exception as e:
        print("ERROR initialising panel: %s" % e)
        print("Is pigpiod running? Try: sudo systemctl start pigpiod")
        sys.exit(1)

    print("Panel %d initialised.\n" % panel_id)

    # Hopper servo angles are tuned per box with scripts/tune_servo.py, which
    # saves them to panel_config.json (loaded above); without that file the
    # panel's built-in defaults (45/10 on Rev D) are used.
    hopper = getattr(panel, 'hopper', None)
    if getattr(hopper, 'servo', None) is not None:
        print("Hopper servo angles under test: up %s, down %s"
              % (hopper.up_angle, hopper.down_angle))
        print("      To tune them: tune_servo.py (saves to panel_config.json)")
        print("")

    print("Inspect the board before proceeding.")
    try:
        resp = input("Press Enter to begin the test, or Ctrl+C to abort: ")
    except KeyboardInterrupt:
        print("\nAborted.")
        sys.exit(0)

    passed = panel.test()
    sys.exit(0 if passed else 1)

if __name__ == '__main__':
    main()
