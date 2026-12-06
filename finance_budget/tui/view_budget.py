"""The Budget screen: category table, inline assigning, inspector panel."""
from __future__ import annotations

from ..model import GroupRow, CatRow
from ..money import fmt, month_add, month_label, parse_amount, this_month, to_input
from .term import clip, ljust, rjust, width
from .widgets import TextInput

AMT_W = 15


class BudgetView:
    # ── rows ─────────────────────────────────────────────────────────────
    def budget_rows(self, mv):
        rows = []
        for g in mv.groups:
            if g.hidden and not self.show_hidden:
                continue
            rows.append(("g", g))
            if g.id not in self.collapsed:
                rows.extend(("c", c) for c in g.cats)
        return rows

    def bud_current(self):
        rows = self.budget_rows(self.mv)
        if not rows:
            return None, None
        self.bud_sel = max(0, min(self.bud_sel, len(rows) - 1))
        return rows[self.bud_sel]

    def bud_select(self, kind, id_):
        for i, (k, r) in enumerate(self.budget_rows(self.mv)):
            if k == kind and r.id == id_:
                self.bud_sel = i
                return

    # ── drawing ──────────────────────────────────────────────────────────
    def pill(self, c: CatRow | GroupRow):
        if isinstance(c, GroupRow):
            a = c.available
            return "pos" if a > 0 else "neg" if a < 0 else "dim"
        m = c.m
        if m.available < 0:
            return "pill_neg" if m.cash_over > 0 or c.is_cc else "pill_warn"
        if c.goal and c.goal.underfunded > 0:
            return "pill_warn"
        if m.available == 0:
            return "pill_zero"
        return "pill_pos"

    def draw_budget(self, y, x, h, w):
        p, t = self.p, self.t
        mv = self.mv
        insp_w = (38 if w >= 120 else 34) if w >= 100 else 0
        tw = w - insp_w - (1 if insp_w else 0)
        rows = self.budget_rows(mv)
        cur = self.bud_current()
        name_w = tw - AMT_W * 3 - 3
        # column header
        cx = x + 1
        p.put(y, cx, ljust("CATEGORY", name_w), "side_head")
        for i, label in enumerate(("ASSIGNED", "ACTIVITY", "AVAILABLE")):
            p.put(y, x + 1 + name_w + i * AMT_W, rjust(label + (" " if i == 2 else ""), AMT_W - 1), "side_head")
        p.hline(y + 1, x, tw)
        body_y, body_h = y + 2, h - 2
        if not rows:
            p.put(body_y + 1, x + 3, "No categories yet. Press N to add a group, n to add a category.", "dim")
            return
        if self.bud_sel < self.bud_top:
            self.bud_top = self.bud_sel
        if self.bud_sel >= self.bud_top + body_h:
            self.bud_top = self.bud_sel - body_h + 1
        self.bud_top = max(0, min(self.bud_top, max(0, len(rows) - body_h)))
        focused = self.focus == "main" and not self.modals
        for i in range(body_h):
            j = self.bud_top + i
            if j >= len(rows):
                break
            kind, r = rows[j]
            sel = j == self.bud_sel
            ry = body_y + i
            bg = "sel" if sel and focused else "sel_dim" if sel else None

            def A(name):
                return t.on(name, bg) if bg else t[name]

            if bg:
                p.put(ry, x, " " * tw, A("normal"))
            if kind == "g":
                arrow = "▸" if r.id in self.collapsed else "▾"
                p.put(ry, x + 1, ljust(f"{arrow} {r.name}" + ("  (hidden)" if r.hidden else ""), name_w), A("group"))
                cols = (r.assigned, r.activity, r.available)
                for ci, v in enumerate(cols):
                    attr = A("group_amt") if ci < 2 else A(self.pill(r))
                    s = fmt(v) + (" " if ci == 2 else "")
                    p.put(ry, x + 1 + name_w + ci * AMT_W, rjust(s, AMT_W - 1), attr)
            else:
                self.draw_cat_row(ry, x, name_w, r, A, sel, bg)
        if len(rows) > body_h:
            self.scrollbar(body_y, x + tw - 1, body_h, self.bud_top, len(rows))
        if insp_w:
            p.vline(y, x + tw, h)
            self.draw_inspector(y, x + tw + 1, h, insp_w, cur)

    def draw_cat_row(self, ry, x, name_w, c: CatRow, A, sel, bg=None):
        p = self.p
        name = c.name + (" (hidden)" if c.hidden else "")
        bar_w = (10 if name_w >= 40 else 8) if name_w >= 28 and c.goal else 0
        p.put(ry, x + 3, clip(name, name_w - 3 - (bar_w + 2 if bar_w else 0)),
              A("dim") if c.hidden else A("normal"))
        if c.note:
            nx = x + 3 + min(width(name), name_w - 4 - (bar_w + 2 if bar_w else 0))
            p.put(ry, nx + 1, "✎", A("faint"))
        if bar_w:
            g = c.goal
            fill = "bar_neg" if c.m.available < 0 else "bar_fill" if g.underfunded == 0 else "bar_warn"
            p.bar(ry, x + name_w - bar_w - 1, bar_w, g.progress if g.underfunded else 1.0, fill, bg=bg)
        ax = x + 1 + name_w
        if self.assign_edit and self.assign_edit[1] == c.id:
            self.assign_edit[0].draw(p, ry, ax, AMT_W - 1, "input", True)
        else:
            p.put(ry, ax, rjust(fmt(c.m.assigned), AMT_W - 1), A("normal") if c.m.assigned else A("dim"))
        p.put(ry, ax + AMT_W, rjust(fmt(c.m.activity), AMT_W - 1), A("normal") if c.m.activity else A("dim"))
        pill = f" {fmt(c.m.available)} "
        p.put(ry, ax + 2 * AMT_W + (AMT_W - 1 - width(pill)), pill, self.pill(c))

    def scrollbar(self, y, x, h, top, total):
        p = self.p
        if total <= h:
            return
        size = max(1, h * h // total)
        pos = (h - size) * top // max(1, total - h)
        for i in range(h):
            p.put(y + i, x, "┃" if pos <= i < pos + size else "│", "dim" if pos <= i < pos + size else "faint")

    def kv(self, y, x, w, k, v, vattr="normal", kattr="dim"):
        self.p.put(y, x, clip(k, w - width(v) - 1), kattr)
        self.p.put(y, x + w - width(v), v, vattr)

    def draw_inspector(self, y, x, h, w, cur):
        p, mv = self.p, self.mv
        x += 2
        w -= 3
        cy = y
        kind, r = cur if cur else (None, None)
        if kind == "c":
            m = r.m
            p.put(cy, x, clip(r.name, w), "title")
            cy += 1
            p.put(cy, x, "Credit card payment" if r.is_cc else self.group_name(r.group_id), "dim")
            cy += 2
            pill = f" {fmt(m.available)} "
            p.put(cy, x, "Available", "accent_b")
            p.put(cy, x + w - width(pill), pill, self.pill(r))
            cy += 2
            self.kv(cy, x, w, "Left over from last month", fmt(m.carry)); cy += 1
            self.kv(cy, x, w, "Assigned this month", fmt(m.assigned)); cy += 1
            if r.is_cc:
                self.kv(cy, x, w, "Spending & payments", fmt(m.activity)); cy += 1
            else:
                self.kv(cy, x, w, "Cash spending", fmt(m.cash_activity)); cy += 1
                self.kv(cy, x, w, "Credit spending", fmt(m.credit_activity)); cy += 1
            if m.available < 0:
                cy += 1
                if m.cash_over:
                    p.put(cy, x, clip(f"⚠ Overspent {fmt(m.cash_over)} in cash.", w), "neg"); cy += 1
                    p.put(cy, x, clip("Press m to cover it from another category.", w), "dim"); cy += 1
                if m.credit_over:
                    p.put(cy, x, clip(f"⚠ Overspent {fmt(m.credit_over)} on credit.", w), "warn"); cy += 1
                    p.put(cy, x, clip("Cover it, or it becomes card debt.", w), "dim"); cy += 1
            if r.is_cc:
                a = self.b.account(r.cc_account_id) if r.cc_account_id else None
                if a:
                    cy += 1
                    self.kv(cy, x, w, "Card balance", fmt(a["balance"]), "neg" if a["balance"] < 0 else "normal")
                    cy += 1
                    gap = -a["balance"] - m.available
                    if gap > 0:
                        p.put(cy, x, clip(f"{fmt(gap)} of the balance isn't covered", w), "warn")
                    else:
                        p.put(cy, x, clip("✓ Card balance fully covered", w), "pos")
                    cy += 1
            cy += 1
            p.put(cy, x, "TARGET", "side_head")
            cy += 1
            g = r.goal
            if g:
                p.put(cy, x, clip(g.text.format(fmt(g.target)), w), "normal"); cy += 1
                p.bar(cy, x, w - 6, g.progress if g.underfunded else 1.0,
                      "bar_fill" if not g.underfunded else "bar_warn")
                pct = int(round((g.progress if g.underfunded else 1.0) * 100))
                p.put(cy, x + w - 5, rjust(f"{pct}%", 5), "dim"); cy += 1
                if g.underfunded:
                    p.put(cy, x, clip(f"{fmt(g.underfunded)} more needed this month", w), "warn")
                else:
                    p.put(cy, x, clip("✓ Funded", w), "pos")
                cy += 1
            elif not r.is_cc:
                p.put(cy, x, "No target · press t to set one", "dim"); cy += 1
            cy += 1
            p.put(cy, x, "AUTO-ASSIGN  (A)", "side_head"); cy += 1
            b, mo = self.b, self.month
            opts = []
            if g:
                opts.append(("Underfunded", g.underfunded))
            opts += [("Assigned last month", b.assigned_last(mo, r.id)),
                     ("Spent last month", b.spent_last(mo, r.id)),
                     ("Average assigned", b.avg_assigned(mo, r.id)),
                     ("Average spent", b.avg_spent(mo, r.id))]
            for label, v in opts:
                if cy >= y + h - 3:
                    break
                self.kv(cy, x, w, label, fmt(v)); cy += 1
            if r.note and cy < y + h - 2:
                cy += 1
                p.put(cy, x, "NOTE", "side_head"); cy += 1
                for line in self.wrap(r.note, w):
                    if cy >= y + h:
                        break
                    p.put(cy, x, line, "normal"); cy += 1
        else:
            p.put(cy, x, month_label(self.month), "title"); cy += 1
            p.put(cy, x, "Month summary" if not r else r.name, "dim"); cy += 2
            if kind == "g":
                self.kv(cy, x, w, "Assigned", fmt(r.assigned)); cy += 1
                self.kv(cy, x, w, "Activity", fmt(r.activity)); cy += 1
                self.kv(cy, x, w, "Available", fmt(r.available), self.pill(r)); cy += 1
                under = sum(c.goal.underfunded for c in r.cats if c.goal)
                if under:
                    cy += 1
                    p.put(cy, x, clip(f"{fmt(under)} underfunded in this group", w), "warn"); cy += 1
                cy += 1
            p.put(cy, x, "THIS MONTH", "side_head"); cy += 1
            self.kv(cy, x, w, "Left over from last month", fmt(mv.carry_total)); cy += 1
            self.kv(cy, x, w, "Assigned in " + month_label(self.month, False)[:3], fmt(mv.assigned)); cy += 1
            self.kv(cy, x, w, "Activity", fmt(mv.activity_total)); cy += 1
            self.kv(cy, x, w, "Available", fmt(mv.available_total), "accent_b"); cy += 2
            p.put(cy, x, "READY TO ASSIGN", "side_head"); cy += 1
            self.kv(cy, x, w, "Income this month", fmt(mv.income)); cy += 1
            self.kv(cy, x, w, "Overspent last month", fmt(-mv.overspent_prev),
                    "neg" if mv.overspent_prev else "normal"); cy += 1
            self.kv(cy, x, w, "Assigned this month", fmt(-mv.assigned)); cy += 1
            self.kv(cy, x, w, "Assigned in future", fmt(-mv.assigned_future)); cy += 1
            under = sum(c.goal.underfunded for c in mv.by_id.values() if c.goal)
            if under:
                cy += 1
                p.put(cy, x, "TARGETS", "side_head"); cy += 1
                self.kv(cy, x, w, "Underfunded", fmt(under), "warn"); cy += 1
                p.put(cy, x, clip("A → fund all underfunded", w), "dim"); cy += 1

    @staticmethod
    def wrap(text, w):
        out = []
        for para in text.split("\n"):
            line = ""
            for word in para.split():
                if width(line) + width(word) + 1 > w:
                    out.append(line)
                    line = word
                else:
                    line = (line + " " + word).strip()
            out.append(line)
        return out

    def group_name(self, gid):
        for g in self.mv.groups:
            if g.id == gid:
                return g.name
        return ""

    # ── keys ─────────────────────────────────────────────────────────────
    def handle_budget(self, k):
        rows = self.budget_rows(self.mv)
        kind, r = self.bud_current()
        n = len(rows)
        if k in ("down", "j"):
            self.bud_sel = min(n - 1, self.bud_sel + 1)
        elif k in ("up", "k"):
            self.bud_sel = max(0, self.bud_sel - 1)
        elif k == "pgdn":
            self.bud_sel = min(n - 1, self.bud_sel + 15)
        elif k == "pgup":
            self.bud_sel = max(0, self.bud_sel - 15)
        elif k in ("home", "g"):
            self.bud_sel = 0
        elif k in ("end", "G"):
            self.bud_sel = n - 1
        elif k in ("left", "h", "["):
            self.set_month(month_add(self.month, -1))
        elif k in ("right", "l", "]"):
            self.set_month(month_add(self.month, 1))
        elif k == ".":
            self.set_month(this_month())
        elif k in ("enter", "a", "="):
            if kind == "c":
                self.start_assign(r)
            elif kind == "g":
                self.toggle_group(r.id)
        elif k == " ":
            if kind == "g":
                self.toggle_group(r.id)
            elif kind == "c":
                self.toggle_group(r.group_id)
                self.bud_select("g", r.group_id)
        elif k == "z":
            gids = {g.id for g in self.mv.groups}
            self.collapsed = set() if self.collapsed >= gids else gids
            self.save_collapsed()
            if kind == "c":
                self.bud_select("g", r.group_id)
        elif k == "m":
            self.dlg_move_money(r if kind == "c" else None)
        elif k == "t" and kind == "c":
            self.dlg_target(r)
        elif k == "A":
            self.dlg_auto_assign(r if kind == "c" else None)
        elif k == "n":
            gid = (r.id if kind == "g" else r.group_id) if r else None
            self.dlg_new_category(gid)
        elif k == "N":
            self.dlg_new_group()
        elif k == "r" and r:
            self.dlg_rename(kind, r)
        elif k == "o" and kind == "c":
            self.dlg_note(r)
        elif k == "H" and kind == "c":
            self.checkpoint("hide category")
            self.b.set_category_hidden(r.id, not r.hidden)
            self.notify(("Unhid " if r.hidden else "Hid ") + r.name + ("" if self.show_hidden or r.hidden else "  ·  S shows hidden"))
        elif k == "S":
            self.show_hidden = not self.show_hidden
            self.notify("Showing hidden categories" if self.show_hidden else "Hiding hidden categories")
        elif k == "D" and r:
            self.dlg_delete_category(kind, r)
        elif k in ("J", "K"):
            if kind == "c" and not r.is_cc:
                self.checkpoint("reorder")
                if self.b.move_category(r.id, 1 if k == "J" else -1):
                    self.refresh()
                    self.bud_select("c", r.id)
            elif kind == "g" and r.system is None:
                self.checkpoint("reorder")
                if self.b.move_group(r.id, 1 if k == "J" else -1):
                    self.refresh()
                    self.bud_select("g", r.id)
        elif k == "M" and kind == "c" and not r.is_cc:
            self.dlg_move_to_group(r)
        elif k == "v" and kind == "c":
            if r.is_cc and r.cc_account_id:
                self.open_register(r.cc_account_id)  # a card's payment activity lives in its register
            else:
                self.open_register(None, category=(r.id, r.name))

    def toggle_group(self, gid):
        self.collapsed ^= {gid}
        self.save_collapsed()

    def set_month(self, m):
        self.month = m
        self.refresh()

    # ── inline assign ────────────────────────────────────────────────────
    def start_assign(self, c: CatRow):
        self.assign_edit = (TextInput(to_input(c.m.assigned), fresh=True), c.id)

    def commit_assign(self):
        inp, cid = self.assign_edit
        txt = inp.value.strip()
        cur = self.b.assigned(self.month, cid)
        try:
            # A leading operator adjusts the current amount ("+50", "-20", "*2").
            # Untouched text (the pre-filled value) is taken as-is.
            if txt and txt[0] in "+-*/" and txt != to_input(cur):
                new = parse_amount(f"({to_input(cur) or 0}){txt}")
            else:
                new = parse_amount(txt)
        except ValueError:
            self.notify("Couldn't read that amount", error=True)
            return False
        if new != cur:
            self.checkpoint("assign")
            self.b.set_assigned(self.month, cid, new)
            self.refresh()
        return True

    def handle_assign_edit(self, k):
        inp, cid = self.assign_edit
        if k == "esc":
            self.assign_edit = None
            return
        if k in ("enter", "tab", "btab", "down", "up"):
            if not self.commit_assign():
                return
            self.assign_edit = None
            if k == "enter":
                return
            rows = self.budget_rows(self.mv)
            step = 1 if k in ("tab", "down") else -1
            i = self.bud_sel + step
            while 0 <= i < len(rows) and rows[i][0] != "c":
                i += step
            if 0 <= i < len(rows):
                self.bud_sel = i
                self.start_assign(rows[i][1])
            return
        inp.handle(k)
