"""Shared terminal color theme for the Heimdall terminal application.

This module maps the owner-approved control-panel palette
(docs/control-panel-design.md, "Color and typography") onto curses color
pairs, so the terminal app shares the panel's identity: a completely
black canvas with gray and white text.

It is pure data plus two small functions, and it never imports curses at
module load time: the curses module is passed into ``init_pairs`` by the
caller that owns the live curses session, and ``pair_for`` is a plain
constant lookup. Importing this module therefore works with no terminal.

ROLE POLICY — reserved hues
--------------------------
Green (ok), yellow (warn) and red (bad) are reserved for connection and
reputation dots and state markers ONLY, per the design guide. They are
never applied to general text, headings, separators or chrome; every
other role stays grayscale on the black canvas. Rendering code must keep
that reservation when consuming these pairs.
"""

# Canvas: pure black background for every pair (curses.COLOR_BLACK is 0).
# Nothing else is colored; no pair ever uses a different background.
CANVAS = 0

# Grayscale foregrounds as 256-color numbers, from the design guide:
#   White     #ffffff -> 15  (primary text, focus, principal actions)
#   Secondary #b3b3b3 -> 249 (supporting text; 249 renders as #b2b2b2)
#   Edge      #808080 -> 244 (quiet mid gray; 244 renders as exactly #808080)
#   Rule      #383838 -> 238 (quiet separators; 238 renders as #444444)
# The ok/warn/bad entries hold the curses basic-color constant values
# (COLOR_GREEN=2, COLOR_YELLOW=3, COLOR_RED=1); init_pairs resolves them
# through the passed-in curses module so both color modes agree.
PALETTE = {
    "primary": 15,
    "secondary": 249,
    "quiet": 244,
    "rule": 238,
    "ok": 2,
    "warn": 3,
    "bad": 1,
}

# Curses constant names for the reserved dot/marker hues, resolved against
# the curses module passed to init_pairs (never hard-coded ABI values).
DOT_CONSTANTS = {
    "ok": "COLOR_GREEN",
    "warn": "COLOR_YELLOW",
    "bad": "COLOR_RED",
}

# Deterministic pair numbers, documented so callers can rely on them and
# look them up ahead of time through pair_for():
#   1 = primary   2 = secondary   3 = quiet   4 = rule
#   5 = ok        6 = warn        7 = bad
PAIR_NUMBERS = {
    "primary": 1,
    "secondary": 2,
    "quiet": 3,
    "rule": 4,
    "ok": 5,
    "warn": 6,
    "bad": 7,
}


def init_pairs(curses_module):
    """Initialize one curses color pair per palette role.

    Call exactly once, from inside a live curses setup (after initscr
    and start_color), with the real curses module passed in. Every pair
    puts its role color in the foreground and CANVAS black in the
    background; nothing else is colored.

    Returns True when the terminal reports colors, and False when it has
    none, so the caller can honestly fall back to default attributes
    instead of pretending a color theme is active.

    Defensive by design, mirroring how lib/tui.py guards its setup: a
    terminal without colors, with too few pairs, or one that rejects an
    individual call never crashes setup — the remaining roles still
    initialize and the caller keeps working with curses defaults.
    """
    if not curses_module.has_colors():
        return False
    try:
        curses_module.use_default_colors()
    except curses_module.error:
        pass
    # Guarantee a genuinely black canvas when the terminal allows it.
    if curses_module.can_change_color():
        try:
            curses_module.init_color(curses_module.COLOR_BLACK, 0, 0, 0)
        except curses_module.error:
            pass
    extended = getattr(curses_module, "COLORS", 0) >= 256
    for role, number in PAIR_NUMBERS.items():
        if number >= curses_module.COLOR_PAIRS:
            continue  # fewer pairs than roles: skip, never crash setup
        if role in DOT_CONSTANTS:
            foreground = getattr(curses_module, DOT_CONSTANTS[role])
        elif extended:
            foreground = PALETTE[role]
        else:
            # 8/16-color terminal: the grays collapse to white; callers
            # can dim quiet and rule text, as lib/tui.py already does.
            foreground = curses_module.COLOR_WHITE
        try:
            curses_module.init_pair(number, foreground, curses_module.COLOR_BLACK)
        except curses_module.error:
            pass
    return True


def pair_for(role):
    """Return the curses pair number for a role, without a live session.

    Pure constant lookup: no curses session is needed, so callers can
    build attributes (curses.color_pair(pair_for("primary"))) any time
    after init_pairs has run. Raises ValueError for an unknown role.
    """
    try:
        return PAIR_NUMBERS[role]
    except KeyError:
        raise ValueError(f"unknown TUI color role: {role!r}") from None
