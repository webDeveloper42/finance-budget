"""Low-level terminal helpers: colors, key names, width-aware drawing."""
from __future__ import annotations

import curses
import unicodedata

# ── width-aware text ─────────────────────────────────────────────────────


def cw(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def width(s: str) -> int:
    return sum(cw(c) for c in s)


def clip(s: str, w: int, ellipsis: bool = True) -> str:
    if w <= 0:
        return ""
    if width(s) <= w:
        return s
    out, used = [], 0
    limit = w - (1 if ellipsis else 0)
    for c in s:
        if used + cw(c) > limit:
            break
        out.append(c)
        used += cw(c)
    return "".join(out) + ("…" if ellipsis else "")


def ljust(s: str, w: int) -> str:
    s = clip(s, w)
    return s + " " * (w - width(s))


def rjust(s: str, w: int) -> str:
    s = clip(s, w)
    return " " * (w - width(s)) + s


def center(s: str, w: int) -> str:
    s = clip(s, w)
    pad = w - width(s)
    return " " * (pad // 2) + s + " " * (pad - pad // 2)


# ── keys ─────────────────────────────────────────────────────────────────

_SPECIAL = {
    curses.KEY_UP: "up", curses.KEY_DOWN: "down", curses.KEY_LEFT: "left", curses.KEY_RIGHT: "right",
    curses.KEY_HOME: "home", curses.KEY_END: "end", curses.KEY_NPAGE: "pgdn", curses.KEY_PPAGE: "pgup",
    curses.KEY_BACKSPACE: "backspace", curses.KEY_DC: "delete", curses.KEY_BTAB: "btab",
    curses.KEY_ENTER: "enter", curses.KEY_RESIZE: "resize", curses.KEY_IC: "insert",
}
for _i in range(1, 13):
    _SPECIAL[curses.KEY_F0 + _i] = f"f{_i}"


def keyname(k) -> str | None:
    if isinstance(k, int):
        if k in _SPECIAL:
            return _SPECIAL[k]
        name = curses.keyname(k).decode(errors="ignore") if k >= 0 else ""
        # some terminals report shifted arrows / ctrl-arrows
        return {"kLFT5": "ctrl-left", "kRIT5": "ctrl-right", "kUP5": "ctrl-up", "kDN5": "ctrl-down",
                "kLFT2": "shift-left", "kRIT2": "shift-right", "kUP2": "shift-up", "kDN2": "shift-down",
                "KEY_SLEFT": "shift-left", "KEY_SRIGHT": "shift-right", "KEY_SR": "shift-up",
                "KEY_SF": "shift-down"}.get(name)
    if k in ("\n", "\r"):
        return "enter"
    if k == "\t":
        return "tab"
    if k == "\x1b":
        return "esc"
    if k in ("\x7f", "\b"):
        return "backspace"
    if len(k) == 1 and ord(k) < 32:
        return "ctrl-" + chr(ord(k) + 96)
    return k


# ── theme ────────────────────────────────────────────────────────────────

# name: (fg256, bg256, fg8, bg8, extra)
_PALETTE = {
    "normal":     (-1, -1, -1, -1, 0),
    "dim":        (244, -1, curses.COLOR_WHITE, -1, curses.A_DIM),
    "faint":      (239, -1, curses.COLOR_WHITE, -1, curses.A_DIM),
    "accent":     (75, -1, curses.COLOR_CYAN, -1, 0),
    "accent_b":   (75, -1, curses.COLOR_CYAN, -1, curses.A_BOLD),
    "title":      (255, -1, curses.COLOR_WHITE, -1, curses.A_BOLD),
    "header":     (255, 24, curses.COLOR_WHITE, curses.COLOR_BLUE, 0),
    "header_b":   (255, 24, curses.COLOR_WHITE, curses.COLOR_BLUE, curses.A_BOLD),
    "header_dim": (153, 24, curses.COLOR_CYAN, curses.COLOR_BLUE, 0),
    "group":      (153, -1, curses.COLOR_CYAN, -1, curses.A_BOLD),
    "group_amt":  (110, -1, curses.COLOR_CYAN, -1, 0),
    "pos":        (114, -1, curses.COLOR_GREEN, -1, 0),
    "neg":        (203, -1, curses.COLOR_RED, -1, 0),
    "warn":       (221, -1, curses.COLOR_YELLOW, -1, 0),
    "pill_pos":   (16, 114, curses.COLOR_BLACK, curses.COLOR_GREEN, 0),
    "pill_zero":  (250, 238, curses.COLOR_WHITE, curses.COLOR_BLACK, 0),
    "pill_neg":   (231, 167, curses.COLOR_WHITE, curses.COLOR_RED, 0),
    "pill_warn":  (16, 221, curses.COLOR_BLACK, curses.COLOR_YELLOW, 0),
    "rta_pos":    (16, 114, curses.COLOR_BLACK, curses.COLOR_GREEN, curses.A_BOLD),
    "rta_zero":   (252, 240, curses.COLOR_WHITE, curses.COLOR_BLACK, curses.A_BOLD),
    "rta_neg":    (231, 167, curses.COLOR_WHITE, curses.COLOR_RED, curses.A_BOLD),
    "sel":        (-1, 237, -1, -1, curses.A_REVERSE),
    "sel_dim":    (-1, 235, -1, -1, 0),
    "side_sel":   (255, 61, curses.COLOR_WHITE, curses.COLOR_MAGENTA, curses.A_BOLD),
    "side_head":  (244, -1, curses.COLOR_WHITE, -1, curses.A_BOLD),
    "border":     (238, -1, curses.COLOR_WHITE, -1, curses.A_DIM),
    "shadow":     (232, 232, curses.COLOR_BLACK, curses.COLOR_BLACK, 0),
    "modal":      (252, 235, curses.COLOR_WHITE, curses.COLOR_BLACK, 0),
    "modal_dim":  (244, 235, curses.COLOR_WHITE, curses.COLOR_BLACK, curses.A_DIM),
    "modal_b":    (255, 235, curses.COLOR_WHITE, curses.COLOR_BLACK, curses.A_BOLD),
    "modal_acc":  (75, 235, curses.COLOR_CYAN, curses.COLOR_BLACK, curses.A_BOLD),
    "modal_err":  (203, 235, curses.COLOR_RED, curses.COLOR_BLACK, curses.A_BOLD),
    "modal_sel":  (255, 61, curses.COLOR_WHITE, curses.COLOR_MAGENTA, 0),
    "input":      (255, 238, curses.COLOR_WHITE, curses.COLOR_BLUE, 0),
    "input_off":  (250, 237, curses.COLOR_WHITE, curses.COLOR_BLACK, 0),
    "cursor":     (16, 75, curses.COLOR_BLACK, curses.COLOR_CYAN, 0),
    "key":        (16, 75, curses.COLOR_BLACK, curses.COLOR_CYAN, curses.A_BOLD),
    "keylabel":   (250, 236, curses.COLOR_WHITE, curses.COLOR_BLACK, 0),
    "status":     (250, 236, curses.COLOR_WHITE, curses.COLOR_BLACK, 0),
    "toast":      (16, 114, curses.COLOR_BLACK, curses.COLOR_GREEN, curses.A_BOLD),
    "toast_err":  (231, 167, curses.COLOR_WHITE, curses.COLOR_RED, curses.A_BOLD),
    "bar_fill":   (114, -1, curses.COLOR_GREEN, -1, 0),
    "bar_warn":   (221, -1, curses.COLOR_YELLOW, -1, 0),
    "bar_empty":  (238, -1, curses.COLOR_WHITE, -1, curses.A_DIM),
    "bar_neg":    (203, -1, curses.COLOR_RED, -1, 0),
    "bar_acc":    (75, -1, curses.COLOR_BLUE, -1, 0),
    "reconciled": (75, -1, curses.COLOR_BLUE, -1, 0),
    "future":     (244, -1, curses.COLOR_WHITE, -1, curses.A_DIM | curses.A_ITALIC),
}

# categorical colors for report bars
SERIES_256 = [75, 114, 221, 204, 141, 80, 215, 147, 167, 109]
SERIES_8 = [curses.COLOR_CYAN, curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_MAGENTA,
            curses.COLOR_BLUE, curses.COLOR_RED]


class Theme:
    def __init__(self):
        self.attr = {}
        self.series = []
        try:
            curses.start_color()
            curses.use_default_colors()
            has = curses.has_colors()
        except curses.error:
            has = False
        rich = has and curses.COLORS >= 256
        n = 1
        for name, (f256, b256, f8, b8, extra) in _PALETTE.items():
            if not has:
                self.attr[name] = extra
                continue
            fg, bg = (f256, b256) if rich else (f8, b8)
            if not rich and name == "sel":
                self.attr[name] = curses.A_REVERSE
                continue
            if rich:
                # the 256-color palette already encodes dimness; A_DIM on top is too dark
                extra = extra & ~(curses.A_REVERSE | curses.A_DIM)
            try:
                curses.init_pair(n, fg, bg)
                self.attr[name] = curses.color_pair(n) | extra
            except curses.error:
                self.attr[name] = extra
            n += 1
        for c in (SERIES_256 if rich else SERIES_8):
            if not has:
                self.series.append(0)
                continue
            try:
                curses.init_pair(n, c, -1)
                self.series.append(curses.color_pair(n))
            except curses.error:
                self.series.append(0)
            n += 1
        self.rich = rich
        self.has = has
        self._next = n
        self._combo = {}

    def __getitem__(self, k):
        return self.attr.get(k, 0)

    def on(self, name: str, bg: str) -> int:
        """`name`'s foreground drawn on `bg`'s background (e.g. colored text on a selected row)."""
        key = (name, bg)
        if key in self._combo:
            return self._combo[key]
        if not self.rich:
            a = self[bg] if name == "normal" else (self[name] | curses.A_REVERSE if bg == "sel" else self[name])
        else:
            f, _, _, _, extra = _PALETTE[name]
            _, b, _, _, _ = _PALETTE[bg]
            try:
                curses.init_pair(self._next, f, b)
                a = curses.color_pair(self._next) | (extra & ~(curses.A_REVERSE | curses.A_DIM))
                self._next += 1
            except curses.error:
                a = self[name]
        self._combo[key] = a
        return a


class Painter:
    """Clipped drawing onto stdscr."""

    def __init__(self, scr, theme: Theme):
        self.scr = scr
        self.t = theme

    @property
    def h(self):
        return self.scr.getmaxyx()[0]

    @property
    def w(self):
        return self.scr.getmaxyx()[1]

    def put(self, y, x, s, attr=0, maxw=None):
        H, W = self.scr.getmaxyx()
        if y < 0 or y >= H or x >= W or not s:
            return 0
        if x < 0:
            s = s[-x:]
            x = 0
        lim = W - x if maxw is None else min(maxw, W - x)
        s = clip(s, lim, ellipsis=False)
        if isinstance(attr, str):
            attr = self.t[attr]
        try:
            self.scr.addstr(y, x, s, attr)
        except curses.error:
            pass  # writing the bottom-right cell raises; the text is still drawn
        return width(s)

    def fill(self, y, x, h, w, attr=0, ch=" "):
        for yy in range(y, y + h):
            self.put(yy, x, ch * w, attr)

    def hline(self, y, x, w, attr="border", ch="─"):
        self.put(y, x, ch * max(0, w), attr)

    def vline(self, y, x, h, attr="border", ch="│"):
        for yy in range(y, y + h):
            self.put(yy, x, ch, attr)

    def box(self, y, x, h, w, attr="border", title=None, title_attr=None, fill_attr=None):
        if fill_attr is not None:
            self.fill(y, x, h, w, fill_attr)
        self.put(y, x, "╭" + "─" * (w - 2) + "╮", attr)
        for yy in range(y + 1, y + h - 1):
            self.put(yy, x, "│", attr)
            self.put(yy, x + w - 1, "│", attr)
        self.put(y + h - 1, x, "╰" + "─" * (w - 2) + "╯", attr)
        if title:
            self.put(y, x + 2, f" {title} ", title_attr or attr)

    def bar(self, y, x, w, frac, fill="bar_fill", empty="bar_empty", bg=None):
        """Horizontal progress bar with 1/8 resolution."""
        if w <= 0:
            return
        if bg:
            fill, empty = self.t.on(fill, bg), self.t.on(empty, bg)
        frac = max(0.0, min(1.0, frac))
        eighths = int(round(frac * w * 8))
        full, part = divmod(eighths, 8)
        s = "█" * full
        if part and full < w:
            s += " ▏▎▍▌▋▊▉"[part]
        self.put(y, x, s, fill)
        if width(s) < w:
            self.put(y, x + width(s), "─" * (w - width(s)), empty)
