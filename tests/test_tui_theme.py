"""Checks for the shared terminal color theme (lib/tui_theme.py).

Runs entirely without a terminal: a tiny fake curses module records
init_pair calls, and the theme module itself must import without
pulling in curses.
"""

import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location("tui_theme", ROOT / "lib/tui_theme.py")
tui_theme = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tui_theme)


class FakeCurses:
    """A minimal curses stand-in that records color setup calls."""

    class error(Exception):
        pass

    COLOR_BLACK = 0
    COLOR_WHITE = 7
    COLOR_RED = 1
    COLOR_GREEN = 2
    COLOR_YELLOW = 3

    def __init__(self, has_colors=True, colors=256, color_pairs=64):
        self._has_colors = has_colors
        self.COLORS = colors
        self.COLOR_PAIRS = color_pairs
        self.init_pair_calls = []
        self.redefined_black = None

    def has_colors(self):
        return self._has_colors

    def can_change_color(self):
        return True

    def use_default_colors(self):
        pass

    def init_color(self, number, red, green, blue):
        self.redefined_black = (number, red, green, blue)

    def init_pair(self, pair, foreground, background):
        self.init_pair_calls.append((pair, foreground, background))


class FlakyCurses(FakeCurses):
    """Rejects use_default_colors and one pair, like a picky terminal."""

    def use_default_colors(self):
        raise self.error("no default colors")

    def init_pair(self, pair, foreground, background):
        if pair == 3:
            raise self.error("pair 3 unavailable")
        self.init_pair_calls.append((pair, foreground, background))


class TuiThemeTests(unittest.TestCase):
    def test_every_role_gets_a_pair_on_black(self):
        fake = FakeCurses()
        self.assertTrue(tui_theme.init_pairs(fake))
        by_pair = {pair: (fg, bg) for pair, fg, bg in fake.init_pair_calls}
        for role, number in tui_theme.PAIR_NUMBERS.items():
            self.assertIn(number, by_pair, f"role {role!r} got no pair")
        for pair, (foreground, background) in by_pair.items():
            self.assertEqual(
                background, fake.COLOR_BLACK, f"pair {pair} is not on the black canvas"
            )

    def test_pair_numbers_are_deterministic(self):
        self.assertEqual(
            tui_theme.PAIR_NUMBERS,
            {
                "primary": 1,
                "secondary": 2,
                "quiet": 3,
                "rule": 4,
                "ok": 5,
                "warn": 6,
                "bad": 7,
            },
        )

    def test_only_dot_roles_use_reserved_hues(self):
        fake = FakeCurses()
        tui_theme.init_pairs(fake)
        by_pair = {pair: fg for pair, fg, bg in fake.init_pair_calls}
        reserved = {fake.COLOR_GREEN, fake.COLOR_YELLOW, fake.COLOR_RED}
        for role, number in tui_theme.PAIR_NUMBERS.items():
            foreground = by_pair[number]
            if role in ("ok", "warn", "bad"):
                self.assertIn(foreground, reserved, f"role {role!r} lost its hue")
            else:
                self.assertNotIn(
                    foreground, reserved, f"role {role!r} must stay grayscale"
                )
        self.assertEqual(by_pair[5], fake.COLOR_GREEN)
        self.assertEqual(by_pair[6], fake.COLOR_YELLOW)
        self.assertEqual(by_pair[7], fake.COLOR_RED)

    def test_grayscale_foregrounds_match_the_design_palette(self):
        fake = FakeCurses()
        tui_theme.init_pairs(fake)
        by_pair = {pair: fg for pair, fg, bg in fake.init_pair_calls}
        self.assertEqual(by_pair[1], 15)    # White #ffffff
        self.assertEqual(by_pair[2], 249)   # Secondary, ~#b3b3b3
        self.assertEqual(by_pair[3], 244)   # Quiet, #808080
        self.assertEqual(by_pair[4], 238)   # Rule, ~#383838

    def test_canvas_is_redefined_to_pure_black(self):
        fake = FakeCurses()
        tui_theme.init_pairs(fake)
        self.assertEqual(
            fake.redefined_black, (fake.COLOR_BLACK, 0, 0, 0)
        )

    def test_limited_terminal_falls_back_to_basic_colors(self):
        fake = FakeCurses(colors=8)
        self.assertTrue(tui_theme.init_pairs(fake))
        by_pair = {pair: fg for pair, fg, bg in fake.init_pair_calls}
        for role in ("primary", "secondary", "quiet", "rule"):
            self.assertEqual(
                by_pair[tui_theme.PAIR_NUMBERS[role]],
                fake.COLOR_WHITE,
                f"role {role!r} should fall back to white",
            )
        self.assertEqual(by_pair[5], fake.COLOR_GREEN)
        self.assertEqual(by_pair[6], fake.COLOR_YELLOW)
        self.assertEqual(by_pair[7], fake.COLOR_RED)
        for pair, foreground, background in fake.init_pair_calls:
            self.assertEqual(background, fake.COLOR_BLACK)

    def test_no_colors_means_no_pairs_and_an_honest_false(self):
        fake = FakeCurses(has_colors=False)
        self.assertFalse(tui_theme.init_pairs(fake))
        self.assertEqual(fake.init_pair_calls, [])

    def test_rejected_calls_do_not_break_setup(self):
        fake = FlakyCurses()
        self.assertTrue(tui_theme.init_pairs(fake))  # must not raise
        pairs = {pair for pair, fg, bg in fake.init_pair_calls}
        self.assertEqual(sorted(pairs), [1, 2, 4, 5, 6, 7])
        for pair, foreground, background in fake.init_pair_calls:
            self.assertEqual(background, fake.COLOR_BLACK)

    def test_too_few_pairs_skips_only_what_does_not_fit(self):
        fake = FakeCurses(color_pairs=4)
        tui_theme.init_pairs(fake)
        pairs = sorted(pair for pair, fg, bg in fake.init_pair_calls)
        self.assertEqual(pairs, [1, 2, 3])  # pair 4 and up do not fit
        for pair, foreground, background in fake.init_pair_calls:
            self.assertEqual(background, fake.COLOR_BLACK)

    def test_pair_for_is_a_pure_constant_lookup(self):
        for role, number in tui_theme.PAIR_NUMBERS.items():
            self.assertEqual(tui_theme.pair_for(role), number)
        with self.assertRaises(ValueError):
            tui_theme.pair_for("sparkle")

    def test_module_imports_without_terminal_or_curses(self):
        # A fresh interpreter with no terminal must load the theme and
        # must not gain the curses module by importing it.
        script = (
            "import sys; "
            f"sys.path.insert(0, {str(ROOT / 'lib')!r}); "
            "import tui_theme; "
            "assert 'curses' not in sys.modules, 'curses imported at load time'; "
            "print(tui_theme.pair_for('primary'))"
        )
        result = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, timeout=30
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("1", result.stdout)


if __name__ == "__main__":
    unittest.main()
