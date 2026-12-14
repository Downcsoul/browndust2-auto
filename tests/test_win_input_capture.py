"""Offline unit tests for win_input (SendInput) and fast_vision PrintWindow capture."""

from __future__ import annotations

import ctypes
import sys
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp_server"))

import fast_vision
import win_input


class WinInputTests(unittest.TestCase):
    def test_struct_size_matches_windows_abi(self):
        expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
        self.assertEqual(ctypes.sizeof(win_input._Input), expected)

    def test_virtual_desktop_coordinate_mapping(self):
        # Single 2560x1600 monitor
        self.assertEqual(win_input.to_absolute_coords(0, 0, (0, 0, 2560, 1600)), (0, 0))
        self.assertEqual(
            win_input.to_absolute_coords(2559, 1599, (0, 0, 2560, 1600)), (65535, 65535)
        )
        # Multi-monitor with secondary monitor on the left (-1920..2560)
        nx, ny = win_input.to_absolute_coords(0, 800, (-1920, 0, 4480, 1600))
        self.assertAlmostEqual(nx, round(1920 * 65535 / 4479), delta=1)
        self.assertAlmostEqual(ny, round(800 * 65535 / 1599), delta=1)

    def test_key_normalisation_and_extended_arrows(self):
        self.assertEqual(win_input.normalise_key("Escape"), "esc")
        self.assertEqual(win_input.normalise_key("ArrowUp"), "up")
        self.assertTrue(win_input.KEY_SCANCODES["up"][1])
        self.assertFalse(win_input.KEY_SCANCODES["w"][1])
        with self.assertRaises(ValueError):
            win_input.normalise_key("alt+f4")

    def test_click_drag_scroll_and_keys_emit_expected_events(self):
        sent: list[tuple[str, int, int]] = []

        def fake_send(ev, label="input"):
            flags = ev.mi.dwFlags if ev.type == win_input.INPUT_MOUSE else ev.ki.dwFlags
            data = ev.mi.mouseData if ev.type == win_input.INPUT_MOUSE else ev.ki.wScan
            sent.append((label, int(flags), int(data)))

        with (
            mock.patch.object(win_input, "_send", side_effect=fake_send),
            mock.patch.object(win_input, "virtual_screen_bounds", return_value=(0, 0, 2560, 1600)),
            mock.patch.object(win_input.time, "sleep", return_value=None),
        ):
            win_input.click(100, 200, hold_seconds=0.0, settle_seconds=0.0)
            self.assertEqual([s[0] for s in sent], ["mouse_move", "left_down", "left_up"])

            sent.clear()
            win_input.scroll(-3, 500, 500)
            self.assertEqual(sent[0][0], "mouse_move")
            self.assertEqual(sent[1][0], "mouse_wheel")
            self.assertEqual(sent[1][2], (-3 * 120) & 0xFFFFFFFF)

            sent.clear()
            win_input.drag(100, 200, 100, 500, duration=0.1, step_hz=50.0)
            labels = [s[0] for s in sent]
            self.assertEqual(labels[0], "drag_start_move")
            self.assertEqual(labels[1], "drag_down")
            self.assertEqual(labels[-1], "drag_up")
            self.assertGreaterEqual(labels.count("drag_move"), 4)

            sent.clear()
            win_input.press_key("ArrowDown", hold_seconds=0.0)
            self.assertEqual(sent[0][0], "key_down_down")
            self.assertTrue(sent[0][1] & win_input.KEYEVENTF_EXTENDEDKEY)
            self.assertEqual(sent[1][0], "key_down_up")
            self.assertTrue(sent[1][1] & win_input.KEYEVENTF_KEYUP)

    def test_hold_keys_releases_early_on_focus_loss(self):
        sent: list[str] = []

        with (
            mock.patch.object(win_input, "_send", side_effect=lambda _ev, label="": sent.append(label)),
            mock.patch.object(win_input.time, "sleep", return_value=None),
        ):
            with self.assertRaises(RuntimeError):
                win_input.hold_keys(["w", "d"], 0.5, check_focus=lambda: False)
        # Both keys pressed and released in reverse order
        self.assertEqual(sent, ["key_w_down", "key_d_down", "key_d_up", "key_w_up"])


class WindowTargetedCaptureTests(unittest.TestCase):
    def setUp(self):
        fast_vision._PRINTWINDOW_CACHE.clear()
        self.stats = fast_vision.PerfStats()

    def tearDown(self):
        fast_vision._PRINTWINDOW_CACHE.clear()

    def test_printwindow_preferred_and_cached_when_lit(self):
        lit = Image.new("RGB", (64, 64), (120, 130, 140))
        with (
            mock.patch.object(fast_vision, "_grab_printwindow_client", return_value=lit) as pw,
            mock.patch.object(fast_vision, "_grab_bitblt") as bb,
        ):
            img1 = fast_vision.grab_region(0, 0, 64, 64, hwnd=1001, stats=self.stats)
            img2 = fast_vision.grab_region(0, 0, 64, 64, hwnd=1001, stats=self.stats)
            self.assertEqual(img1.size, (64, 64))
            self.assertEqual(img2.size, (64, 64))
            self.assertEqual(pw.call_count, 2)
            self.assertEqual(bb.call_count, 0)
            self.assertTrue(fast_vision._PRINTWINDOW_CACHE[1001])
            self.assertEqual(self.stats.capture_backends.get("printwindow"), 2)

    def test_printwindow_black_with_lit_bitblt_caches_fallback(self):
        black = Image.new("RGB", (64, 64), (0, 0, 0))
        lit = Image.new("RGB", (64, 64), (90, 90, 90))
        with (
            mock.patch.object(fast_vision, "_grab_printwindow_client", return_value=black) as pw,
            mock.patch.object(fast_vision, "_grab_bitblt", return_value=lit) as bb,
        ):
            img1 = fast_vision.grab_region(0, 0, 64, 64, hwnd=2002, stats=self.stats)
            img2 = fast_vision.grab_region(0, 0, 64, 64, hwnd=2002, stats=self.stats)
            self.assertEqual(img1.getpixel((10, 10)), (90, 90, 90))
            self.assertEqual(img2.getpixel((10, 10)), (90, 90, 90))
            # PrintWindow probed once, then skipped on second frame
            self.assertEqual(pw.call_count, 1)
            self.assertEqual(bb.call_count, 2)
            self.assertFalse(fast_vision._PRINTWINDOW_CACHE[2002])
            self.assertEqual(self.stats.capture_backends.get("bitblt"), 2)

    def test_genuine_black_fade_does_not_disable_printwindow(self):
        black = Image.new("RGB", (64, 64), (0, 0, 0))
        with (
            mock.patch.object(fast_vision, "_grab_printwindow_client", return_value=black),
            mock.patch.object(fast_vision, "_grab_bitblt", return_value=black),
        ):
            fast_vision.grab_region(0, 0, 64, 64, hwnd=3003, stats=self.stats)
            self.assertNotIn(3003, fast_vision._PRINTWINDOW_CACHE)


if __name__ == "__main__":
    unittest.main()
