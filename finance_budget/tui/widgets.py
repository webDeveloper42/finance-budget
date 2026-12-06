"""Reusable modal widgets: text input, forms with autocomplete, pickers, dialogs."""
from __future__ import annotations

import glob
import os

from .term import Painter, clip, ljust, rjust, width


def fuzzy(query: str, text: str):
    """Score text against query (higher is better) or None if no match."""
    if not query:
        return 0.0
    q, t = query.lower(), text.lower()
    if t == q:
        return 10.0
    if t.startswith(q):
        return 5.0 - len(t) / 1000
    if any(w.startswith(q) for w in t.replace("/", " ").replace("›", " ").split()):
        return 3.0 - len(t) / 1000
    if q in t:
        return 2.0 - t.index(q) / 100
    i = 0
    for ch in t:
        if i < len(q) and ch == q[i]:
            i += 1
    return 0.5 if i == len(q) else None


class TextInput:
    def __init__(self, value: str = "", fresh: bool = False):
        self.value = value
        self.pos = len(value)
        self.fresh = fresh  # first keystroke replaces the whole value

    def set(self, value: str, fresh=False):
        self.value = value
        self.pos = len(value)
        self.fresh = fresh

    def handle(self, k: str) -> bool:
        v, p = self.value, self.pos
        if k in ("left", "right", "home", "end", "ctrl-a", "ctrl-e"):
            self.fresh = False
        if k == "left":
            self.pos = max(0, p - 1)
        elif k == "right":
            self.pos = min(len(v), p + 1)
        elif k in ("home", "ctrl-a"):
            self.pos = 0
        elif k in ("end", "ctrl-e"):
            self.pos = len(v)
        elif k == "backspace":
            if self.fresh:
                self.set("")
            elif p > 0:
                self.value = v[:p - 1] + v[p:]
                self.pos = p - 1
        elif k == "delete":
            self.fresh = False
            self.value = v[:p] + v[p + 1:]
        elif k == "ctrl-u":
            self.set("")
        elif k == "ctrl-w":
            i = p
            while i > 0 and v[i - 1] == " ":
                i -= 1
            while i > 0 and v[i - 1] != " ":
                i -= 1
            self.value = v[:i] + v[p:]
            self.pos = i
            self.fresh = False
        elif k == "ctrl-k":
            self.value = v[:p]
        elif len(k) == 1 and k.isprintable():
            if self.fresh:
                self.set("")
                v, p = "", 0
            self.value = v[:p] + k + v[p:]
            self.pos = p + 1
        else:
            return False
        self.fresh = False
        return True

    def draw(self, p: Painter, y, x, w, attr="input", focused=True, placeholder="", align="left"):
        p.put(y, x, " " * w, attr)
        inner = w - 2
        if not self.value and placeholder and not focused:
            p.put(y, x + 1, clip(placeholder, inner), p.t.on("dim", attr) if p.t.rich else attr)
            return
        if not self.value and placeholder and focused:
            p.put(y, x + 2, clip(placeholder, inner - 1), p.t.on("dim", attr) if p.t.rich else attr)
        v = self.value
        start = max(0, self.pos - inner + 1)
        shown = v[start:start + inner]
        if align == "right" and not focused:
            p.put(y, x + 1, rjust(shown, inner), attr)
        else:
            p.put(y, x + 1, shown, attr)
        if focused:
            cx = x + 1 + width(v[start:self.pos])
            under = v[self.pos] if self.pos < len(v) else " "
            if self.fresh and v:
                p.put(y, x + 1, shown, p.t["modal_sel"])
            else:
                p.put(y, cx, under, "cursor")


class Modal:
    width = 60

    def draw(self, p: Painter, app):
        raise NotImplementedError

    def handle(self, k, app):
        raise NotImplementedError

    def frame(self, p: Painter, h, w, title, accent="modal_acc"):
        H, W = p.h, p.w
        w = min(w, W - 2)
        h = min(h, H - 2)
        y = max(0, (H - h) // 2 - 1)
        x = max(0, (W - w) // 2)
        # drop shadow
        if p.t.rich:
            p.fill(y + 1, x + 2, h, w, "shadow")
        p.fill(y, x, h, w, "modal")
        p.box(y, x, h, w, "modal_acc", title, "modal_acc")
        return y, x, h, w

    def hints(self, p: Painter, y, x, w, items):
        cx = x
        for key, label in items:
            if cx + width(key) + width(label) + 3 > x + w:
                break
            cx += p.put(y, cx, f" {key} ", "key")
            cx += p.put(y, cx, f" {label}  ", "modal_dim")


# ── form ─────────────────────────────────────────────────────────────────

class Field:
    def __init__(self, key, label, kind="text", value="", options=None, allow_new=False,
                 placeholder="", hint=""):
        self.key, self.label, self.kind = key, label, kind
        self.options = options or []   # choice: [(value, label)]; combo: [(value, label, right)]
        self.allow_new = allow_new
        self.placeholder = placeholder
        self.hint = hint
        self.input = TextInput(value if isinstance(value, str) else "")
        self.idx = 0
        self.sel = 0
        self.extra = None              # arbitrary payload (e.g. split lines)
        self.visible = True
        if kind == "choice" and value is not None:
            for i, (v, _) in enumerate(self.options):
                if v == value:
                    self.idx = i

    # combo helpers
    def matches(self):
        opts = self.options() if callable(self.options) else self.options
        q = self.input.value.strip()
        scored = []
        for o in opts:
            s = fuzzy(q, o[1])
            if s is not None:
                scored.append((s, o))
        if q:
            scored.sort(key=lambda t: -t[0])
        return [o for _, o in scored]

    def exact(self):
        q = self.input.value.strip().lower()
        opts = self.options() if callable(self.options) else self.options
        for o in opts:
            if o[1].lower() == q:
                return o
        return None

    @property
    def value(self):
        if self.kind == "choice":
            return self.options[self.idx][0] if self.options else None
        if self.kind == "combo":
            o = self.exact()
            return o[0] if o else None
        return self.input.value

    @property
    def text(self):
        return self.input.value


class Form(Modal):
    def __init__(self, title, fields, on_submit, on_change=None, width=64, submit="Save", info=None):
        self.title = title
        self.fields = fields
        self.on_submit = on_submit
        self.on_change = on_change
        self.width = width
        self.submit = submit
        self.info = info or []      # extra lines shown above fields: [(text, attr)]
        self.focus = 0
        self.error = ""
        self.dropdown_open = False
        self._focus(0)

    def __getitem__(self, key) -> Field:
        for f in self.fields:
            if f.key == key:
                return f
        raise KeyError(key)

    def visible(self):
        return [f for f in self.fields if f.visible]

    def _focus(self, i):
        vis = self.visible()
        if not vis:
            return
        self.focus = max(0, min(i, len(vis) - 1))
        f = vis[self.focus]
        f.input.fresh = f.kind in ("money", "date", "combo") and bool(f.input.value)
        f.input.pos = len(f.input.value)
        f.sel = 0
        self.dropdown_open = False

    @property
    def cur(self) -> Field:
        return self.visible()[self.focus]

    def changed(self, key):
        if self.on_change:
            self.on_change(self, key)

    def accept_combo(self, f: Field):
        m = f.matches()
        if self.dropdown_open and m and 0 <= f.sel < len(m):
            f.input.set(m[f.sel][1])
            self.changed(f.key)
            return True
        return False

    def next(self, d=1):
        f = self.cur
        if f.kind == "combo" and self.dropdown_open:
            self.accept_combo(f)
        self._focus(self.focus + d)

    def do_submit(self, app):
        f = self.cur
        if f.kind == "combo" and self.dropdown_open:
            self.accept_combo(f)
        for fld in self.visible():
            if (fld.kind == "combo" and fld.input.value.strip() and not fld.exact() and not fld.allow_new
                    and not fld.extra):
                self.error = f"{fld.label}: pick one of the suggestions"
                return
        try:
            err = self.on_submit(self, app)
        except ValueError as e:
            err = str(e)
        if err:
            self.error = err
        else:
            app.pop(self)

    def handle(self, k, app):
        f = self.cur
        self.error = ""
        if k == "esc":
            if self.dropdown_open:
                self.dropdown_open = False
                return
            app.pop(self)
            return
        if k in ("ctrl-s", "f2"):
            self.do_submit(app)
            return
        if f.kind == "combo" and self.dropdown_open:
            m = f.matches()
            if k in ("down", "ctrl-n"):
                f.sel = min(len(m) - 1, f.sel + 1)
                return
            if k in ("up", "ctrl-p"):
                f.sel = max(0, f.sel - 1)
                return
            if k in ("enter", "tab"):
                self.accept_combo(f)
                self.dropdown_open = False
                if k == "enter" and self.focus == len(self.visible()) - 1:
                    self.do_submit(app)
                else:
                    self._focus(self.focus + 1)
                return
        if f.kind == "path" and k == "tab":
            if self.complete_path(f):
                return
        if k in ("tab", "down"):
            self.next(1)
            return
        if k in ("btab", "up"):
            self.next(-1)
            return
        if k == "enter":
            self.do_submit(app)
            return
        if f.kind == "choice":
            if k in ("left", "h"):
                f.idx = (f.idx - 1) % len(f.options)
                self.changed(f.key)
            elif k in ("right", "l", " "):
                f.idx = (f.idx + 1) % len(f.options)
                self.changed(f.key)
            elif len(k) == 1:
                # jump to option starting with the letter
                n = len(f.options)
                for j in range(1, n + 1):
                    cand = (f.idx + j) % n
                    if f.options[cand][1].lower().startswith(k.lower()):
                        f.idx = cand
                        self.changed(f.key)
                        break
            return
        if f.input.handle(k):
            if f.kind == "combo":
                self.dropdown_open = True
                f.sel = 0
            self.changed(f.key)
            return
        if f.kind == "combo" and k in ("ctrl-n", "ctrl-space", "ctrl-@") and not self.dropdown_open:
            self.dropdown_open = True

    def complete_path(self, f):
        raw = f.input.value
        exp = os.path.expanduser(raw) if raw else "./"
        hits = sorted(glob.glob(exp + "*"))
        if not hits:
            return False
        common = os.path.commonprefix(hits)
        if len(hits) == 1 and os.path.isdir(common):
            common += "/"
        if common == exp:
            return False
        home = os.path.expanduser("~")
        if raw.startswith("~") and common.startswith(home):
            common = "~" + common[len(home):]
        f.input.set(common)
        return True

    def draw(self, p: Painter, app):
        vis = self.visible()
        h = 4 + len(self.info) + len(vis) * 2 + (1 if self.info else 0) + 1
        y, x, h, w = self.frame(p, h, self.width, self.title)
        lw = max(width(f.label) for f in vis) + 2
        iw = w - lw - 6
        cy = y + 2
        for text, attr in self.info:
            p.put(cy, x + 3, clip(text, w - 6), attr)
            cy += 1
        if self.info:
            cy += 1
        anchor = None
        for i, f in enumerate(vis):
            focused = i == self.focus
            p.put(cy, x + 3, rjust(f.label, lw - 2), "modal_b" if focused else "modal_dim")
            fx = x + 3 + lw
            attr = "input" if focused else "input_off"
            if f.kind == "choice":
                label = f.options[f.idx][1] if f.options else ""
                p.put(cy, fx, " " * iw, attr)
                p.put(cy, fx + 1, ("‹ " if focused else "  ") + clip(label, iw - 6), attr)
                if focused:
                    p.put(cy, fx + iw - 2, "›", attr)
            else:
                f.input.draw(p, cy, fx, iw, attr, focused, f.placeholder)
                if f.kind == "combo" and f.input.value and not f.exact() and f.allow_new and not focused:
                    p.put(cy, fx + iw - 6, " new ", "modal_acc")
            if focused and f.hint:
                p.put(cy + 1, fx + 1, clip(f.hint, iw), "modal_dim")
            if focused and f.kind == "combo" and self.dropdown_open:
                anchor = (cy + 1, fx, iw, f)
            cy += 2
        if self.error:
            p.put(y + h - 2, x + 3, clip("✗ " + self.error, w - 6), "modal_err")
        else:
            self.hints(p, y + h - 2, x + 3, w - 6,
                       [("Tab", "next"), ("Enter", self.submit), ("Esc", "cancel")])
        if anchor:
            self.draw_dropdown(p, *anchor)

    def draw_dropdown(self, p, y, x, w, f: Field):
        m = f.matches()
        if not m:
            return
        n = min(8, len(m), p.h - y - 2)
        if n <= 0:
            return
        top = max(0, min(f.sel - n + 1, len(m) - n))
        top = min(top, f.sel)
        p.put(y, x, "┌" + "─" * (w - 2) + "┐", "modal_acc")
        for i in range(n):
            o = m[top + i]
            sel = top + i == f.sel
            attr = "modal_sel" if sel else "modal"
            right = o[2] if len(o) > 2 and o[2] else ""
            rw = width(right) + 1 if right else 0
            p.put(y + 1 + i, x, "│", "modal_acc")
            p.put(y + 1 + i, x + 1, ljust(" " + o[1], w - 2 - rw), attr)
            if right:
                p.put(y + 1 + i, x + w - 1 - rw, rjust(right, rw), attr if sel else "modal_dim")
            p.put(y + 1 + i, x + w - 1, "│", "modal_acc")
        p.put(y + 1 + n, x, "└" + "─" * (w - 2) + "┘", "modal_acc")
        if len(m) > n:
            p.put(y + 1 + n, x + 2, f" {len(m)} matches ", "modal_dim")


# ── picker ───────────────────────────────────────────────────────────────

class Picker(Modal):
    """Fuzzy-searchable list. items: [(value, label, right_text)]; value None = header row."""

    def __init__(self, title, items, on_pick, width=60, placeholder="type to filter…", info=None):
        self.title = title
        self.items = items
        self.on_pick = on_pick
        self.width = width
        self.input = TextInput()
        self.sel = 0
        self.top = 0
        self.placeholder = placeholder
        self.info = info

    def filtered(self):
        q = self.input.value.strip()
        if not q:
            return self.items
        scored = [(fuzzy(q, it[1]), it) for it in self.items if it[0] is not None]
        return [it for s, it in sorted([x for x in scored if x[0] is not None], key=lambda t: -t[0])]

    def _skip(self, items, d):
        while 0 <= self.sel < len(items) and items[self.sel][0] is None:
            self.sel += d
        self.sel = max(0, min(self.sel, len(items) - 1))
        if items and items[self.sel][0] is None:
            self._skip(items, -d) if d else None

    def handle(self, k, app):
        items = self.filtered()
        if k == "esc":
            app.pop(self)
        elif k in ("down", "ctrl-n", "tab"):
            self.sel = min(len(items) - 1, self.sel + 1)
            self._skip(items, 1)
        elif k in ("up", "ctrl-p", "btab"):
            self.sel = max(0, self.sel - 1)
            self._skip(items, -1)
        elif k == "pgdn":
            self.sel = min(len(items) - 1, self.sel + 10)
            self._skip(items, 1)
        elif k == "pgup":
            self.sel = max(0, self.sel - 10)
            self._skip(items, -1)
        elif k == "enter":
            if items and items[self.sel][0] is not None:
                app.pop(self)
                self.on_pick(items[self.sel][0])
        elif self.input.handle(k):
            self.sel = 0
            self._skip(self.filtered(), 1)

    def draw(self, p: Painter, app):
        items = self.filtered()
        if self.sel >= len(items):
            self.sel = max(0, len(items) - 1)
        self._skip(items, 1)
        extra = 2 if self.info else 0
        h = min(p.h - 2, max(10, len(self.items) + 9 + extra))
        y, x, h, w = self.frame(p, h, self.width, self.title)
        cy = y + 2
        if self.info:
            p.put(cy, x + 3, clip(self.info, w - 6), "modal_dim")
            cy += 2
        p.put(cy, x + 3, "", "modal")
        p.put(cy, x + 2, "⌕", "modal_acc")
        self.input.draw(p, cy, x + 4, w - 7, "input", True, self.placeholder)
        cy += 2
        n = h - (cy - y) - 3
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + n:
            self.top = self.sel - n + 1
        for i in range(n):
            j = self.top + i
            if j >= len(items):
                break
            v, label, right = (items[j] + ("",))[:3]
            if v is None:
                p.put(cy + i, x + 3, ljust(label.upper(), w - 6), "modal_acc")
                continue
            sel = j == self.sel
            attr = "modal_sel" if sel else "modal"
            rw = width(right or "") + 1
            p.put(cy + i, x + 2, ljust(("▸ " if sel else "  ") + label, w - 4 - rw), attr)
            if right:
                p.put(cy + i, x + w - 2 - rw, rjust(right, rw), attr if sel else "modal_dim")
        if not items:
            p.put(cy, x + 4, "No matches", "modal_dim")
        self.hints(p, y + h - 2, x + 3, w - 6, [("↑↓", "move"), ("Enter", "choose"), ("Esc", "close")])


class Checklist(Modal):
    """Tick rows on or off. items: [(label, right_text)], all ticked to start; on_done gets the ticked indexes."""

    def __init__(self, title, items, on_done, width=76, info=None, done="Continue"):
        self.title = title
        self.items = items
        self.on_done = on_done
        self.width = width
        self.info = info
        self.done = done
        self.on = [True] * len(items)
        self.sel = 0
        self.top = 0

    def handle(self, k, app):
        last = len(self.items) - 1
        if k == "esc":
            app.pop(self)
        elif k in ("down", "j", "tab"):
            self.sel = min(last, self.sel + 1)
        elif k in ("up", "k", "btab"):
            self.sel = max(0, self.sel - 1)
        elif k == "pgdn":
            self.sel = min(last, self.sel + 10)
        elif k == "pgup":
            self.sel = max(0, self.sel - 10)
        elif k in (" ", "x"):
            self.on[self.sel] = not self.on[self.sel]
            self.sel = min(last, self.sel + 1)
        elif k == "a":
            self.on = [not all(self.on)] * len(self.items)
        elif k == "enter":
            app.pop(self)
            self.on_done([i for i, v in enumerate(self.on) if v])

    def draw(self, p: Painter, app):
        extra = 2 if self.info else 0
        h = min(p.h - 2, len(self.items) + 6 + extra)
        y, x, h, w = self.frame(p, h, self.width, self.title)
        cy = y + 2
        if self.info:
            p.put(cy, x + 3, clip(self.info, w - 6), "modal_dim")
            cy += 2
        n = h - (cy - y) - 4
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + n:
            self.top = self.sel - n + 1
        for i in range(n):
            j = self.top + i
            if j >= len(self.items):
                break
            label, right = self.items[j]
            sel = j == self.sel
            attr = "modal_sel" if sel else ("modal" if self.on[j] else "modal_dim")
            rw = width(right or "") + 1
            box = "[✓] " if self.on[j] else "[ ] "
            p.put(cy + i, x + 2, ljust(("▸ " if sel else "  ") + box + label, w - 4 - rw), attr)
            if right:
                p.put(cy + i, x + w - 2 - rw, rjust(right, rw), attr)
        kept = sum(self.on)
        p.put(y + h - 3, x + 3, f"{kept} of {len(self.items)} will be imported", "modal_b")
        self.hints(p, y + h - 2, x + 3, w - 6, [("Space", "keep/leave out"), ("a", "all"),
                                                ("Enter", self.done), ("Esc", "cancel")])


# ── confirm / message / text ─────────────────────────────────────────────

class Confirm(Modal):
    def __init__(self, title, lines, on_yes, yes="Yes", no="Cancel", danger=False):
        self.title = title
        self.lines = lines if isinstance(lines, list) else [lines]
        self.on_yes = on_yes
        self.yes, self.no = yes, no
        self.danger = danger

    def handle(self, k, app):
        if k in ("y", "Y", "enter"):
            app.pop(self)
            self.on_yes()
        elif k in ("n", "N", "esc", "q"):
            app.pop(self)

    def draw(self, p, app):
        w = max(46, max(width(l) for l in self.lines) + 8)
        y, x, h, w = self.frame(p, len(self.lines) + 6, w, self.title)
        for i, line in enumerate(self.lines):
            p.put(y + 2 + i, x + 3, clip(line, w - 6), "modal")
        cy = y + h - 2
        cx = x + 3
        cx += p.put(cy, cx, f" y ", "toast_err" if self.danger else "key")
        cx += p.put(cy, cx, f" {self.yes}   ", "modal_b")
        cx += p.put(cy, cx, " n ", "key")
        p.put(cy, cx, f" {self.no}", "modal_dim")


class TextView(Modal):
    """Scrollable read-only text. lines: [(text, attr)] or str."""

    def __init__(self, title, lines, width=78):
        self.title = title
        self.lines = [(l, "modal") if isinstance(l, str) else l for l in lines]
        self.width = width
        self.top = 0

    def handle(self, k, app):
        if k in ("esc", "q", "?", "enter"):
            app.pop(self)
        elif k in ("down", "j"):
            self.top += 1
        elif k in ("up", "k"):
            self.top = max(0, self.top - 1)
        elif k in ("pgdn", " "):
            self.top += 10
        elif k == "pgup":
            self.top = max(0, self.top - 10)

    def draw(self, p, app):
        y, x, h, w = self.frame(p, len(self.lines) + 5, self.width, self.title)
        n = h - 4
        self.top = max(0, min(self.top, len(self.lines) - n))
        for i in range(n):
            j = self.top + i
            if j >= len(self.lines):
                break
            text, attr = self.lines[j]
            if "\t" in text:  # "key\tdescription" rows
                key, desc = text.split("\t", 1)
                p.put(y + 2 + i, x + 4, rjust(key, 14), "modal_acc")
                p.put(y + 2 + i, x + 20, clip(desc, w - 23), "modal")
            else:
                p.put(y + 2 + i, x + 3, clip(text, w - 6), attr)
        if len(self.lines) > n:
            pct = int(100 * min(1, (self.top + n) / len(self.lines)))
            p.put(y + h - 1, x + w - 10, f" {pct:3d}% ", "modal_dim")
