"""lib/deck_state.tv_connected: is a TV (DisplayPort or HDMI) plugged in.

Run against a fake /sys/class/drm tree in a temp folder, never the real one.

Run: python3 -m unittest tests.test_deck_state -v
"""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from lib import deck_state


class TvConnected(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        patch = mock.patch.object(deck_state, "_DRM", self.root)
        patch.start()
        self.addCleanup(patch.stop)

    def connector(self, name, status, enabled=None):
        d = os.path.join(self.root, name)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "status"), "w") as f:
            f.write(status + "\n")
        if enabled is not None:
            with open(os.path.join(d, "enabled"), "w") as f:
                f.write(enabled + "\n")

    def test_undocked(self):
        self.connector("card1-eDP-1", "connected", "enabled")
        self.connector("card1-DP-1", "disconnected", "disabled")
        self.connector("card1-HDMI-A-1", "disconnected", "disabled")
        self.assertFalse(deck_state.tv_connected())

    def test_tv_connected_and_lit(self):
        self.connector("card1-eDP-1", "connected", "enabled")
        self.connector("card1-DP-1", "connected", "enabled")
        self.assertTrue(deck_state.tv_connected())

    def test_one_connected_among_others_is_enough(self):
        # A disconnected or unreadable connector must not end the search.
        for lit in ("card0-DP-1", "card0-DP-2", "card0-HDMI-A-1"):
            with tempfile.TemporaryDirectory() as self.root, \
                 mock.patch.object(deck_state, "_DRM", self.root):
                for name in ("card0-DP-1", "card0-DP-2", "card0-HDMI-A-1"):
                    self.connector(name, "connected" if name == lit else "disconnected")
                os.makedirs(os.path.join(self.root, "card0-DP-0", "status"))
                self.assertTrue(deck_state.tv_connected(), lit)

    def test_tv_connected_but_its_connector_is_disabled(self):
        # A picture forced to the Deck's own panel turns the TV connector off
        # while the TV is still plugged in.
        self.connector("card1-eDP-1", "connected", "enabled")
        self.connector("card1-DP-1", "connected", "disabled")
        self.assertTrue(deck_state.tv_connected())

    def test_panel_dark_and_no_tv(self):
        self.connector("card1-eDP-1", "connected", "disabled")
        self.connector("card1-DP-1", "disconnected", "disabled")
        self.assertFalse(deck_state.tv_connected())

    def test_unreadable_status_file(self):
        self.connector("card1-DP-1", "connected", "enabled")
        os.remove(os.path.join(self.root, "card1-DP-1", "status"))
        os.makedirs(os.path.join(self.root, "card1-DP-1", "status"))  # a folder
        self.assertFalse(deck_state.tv_connected())

    def test_internal_panel_never_counts(self):
        self.connector("card1-eDP-1", "connected", "enabled")
        self.assertFalse(deck_state.tv_connected())

    def test_missing_drm_folder(self):
        with mock.patch.object(deck_state, "_DRM",
                               os.path.join(self.root, "missing")):
            self.assertFalse(deck_state.tv_connected())


if __name__ == "__main__":
    unittest.main()
