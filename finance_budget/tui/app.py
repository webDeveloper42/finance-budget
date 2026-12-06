"""The terminal app: layout, header, sidebar, status bar and key routing."""
from __future__ import annotations

import curses
import json
import time

from .. import money
from ..money import fmt, month_label, this_month
from .dialogs import Dialogs
from .term import Painter, Theme, center, clip, keyname, ljust, rjust, width
from .view_budget import BudgetView
from .view_plan import PlanView
from .view_register import RegisterView
from .view_reports import TABS, RANGES, ReportsView
from .widgets import Confirm, Picker, TextView

SIDE_W = 30

HELP = [
    ("Finance Budget: give every dollar a job.", "modal_b"),
    ("", "modal"),
    ("GLOBAL", "modal_acc"),
    ("1 2 3 4 5\tBudget · Reports · All accounts · Scheduled · 70/20/10 Plan"),
    ("Tab\tswitch focus between sidebar and main panel"),
    ("ctrl-g\tjump to an account (g / G: top / bottom of lists)"),
    (": / ctrl-p\tcommand palette (every action, searchable)"),
    ("u / U\tundo / redo"),
    ("b\tshow / hide sidebar"),
    ("?\tthis help · q quit (everything is saved as you go)"),
    ("", "modal"),
    ("BUDGET", "modal_acc"),
    ("← → [ ]\tprevious / next month · . jumps to this month"),
    ("Enter / a\tassign money (type 200, or +50 / -20 to adjust)"),
    ("Tab / ↓ ↑\twhile assigning: save and edit the next category"),
    ("m\tmove money between categories / cover overspending"),
    ("t\tset a target (monthly, refill, balance, by date)"),
    ("A\tauto-assign: underfunded, last month, averages"),
    ("n / N\tnew category / new group"),
    ("r  o\trename · edit note"),
    ("J / K\tmove category or group down / up · M move to group"),
    ("H / S\thide category · show hidden"),
    ("D\tdelete category or empty group"),
    ("Space / z\tcollapse group / collapse all"),
    ("v\tview this category's transactions"),
    ("", "modal"),
    ("ACCOUNTS", "modal_acc"),
    ("n / a\tnew transaction · y duplicate"),
    ("Enter / e\tedit transaction · d delete"),
    ("c\ttoggle cleared"),
    ("R\treconcile with your bank balance"),
    ("/\tfilter (Esc clears)"),
    ("i\timport a CSV / OFX file from your bank (asks about new payees)"),
    ("E\tedit account name / note"),
    ("", "modal"),
    ("SIDEBAR (Tab to focus)", "modal_acc"),
    ("n\tadd account · e edit · x close/reopen · D delete"),
    ("", "modal"),
    ("FORMS", "modal_acc"),
    ("Tab / ↑ ↓\tmove between fields (↑↓ pick suggestions)"),
    ("Enter\tsave · Esc cancel · ←/→ change a choice"),
    ("Amounts\taccept math: 12.50+8.25, 1200/12"),
    ("Dates\tt today · y yesterday · +3 / -2 days · 15 · 10/3"),
    ("", "modal"),
    ("REPORTS", "modal_acc"),
    ("← → / s i w\tswitch report · [ ] month · r change range"),
    ("", "modal"),
    ("70/20/10 PLAN (visual only, never changes your budget)", "modal_acc"),
    ("↑ ↓\tpick a bucket · ← → ±1% · < > ±5%"),
    ("Enter / e\trename a bucket or type its percent"),
    ("i / I\tset a fixed planned income / use actual income"),
    ("0\treset to 70 / 20 / 10 · [ ] month"),
    ("", "modal"),
    ("THE FOUR RULES", "modal_acc"),
    ("1\tGive every dollar a job: assign until Ready to Assign is 0"),
    ("2\tEmbrace your true expenses: save monthly for irregular bills"),
    ("3\tRoll with the punches: move money when you overspend"),
    ("4\tAge your money: spend money that's at least 30 days old"),
]


class App(BudgetView, RegisterView, ReportsView, PlanView, Dialogs):
    def __init__(self, scr, budget):
        self.scr = scr
        self.b = budget
        self.t = Theme()
        self.p = Painter(scr, self.t)
        self.modals = []
        self.view = "budget"
        self.account_id = None
        self.focus = "main"
        self.month = this_month()
        self.side_sel = 0
        self.show_side = True
        self.show_hidden = False
        self.collapsed = set(json.loads(self.b.get("collapsed", "[]")))
        self.bud_sel = 0
        self.bud_top = 0
        self.reg_sel = 0
        self.reg_top = 0
        self.reg_filter = ""
        self.reg_cat = None             # (id, name): show one category's transactions
        self.filter_input = None
        self._reg_cache = None
        self.rep_tab = 0
        self.rep_range = 0
        self.rep_top = 0
        self.sch_sel = 0
        self.plan_sel = 0
        self.assign_edit = None
        self.toast = None
        self.running = True
        money.CURRENCY = self.b.get("currency", "$")
        self.refresh()

    # ── state helpers ────────────────────────────────────────────────────
    def refresh(self):
        self.b.sync()
        self.mv = self.b.month_view(self.month, self.show_hidden)

    def notify(self, text, error=False):
        self.toast = (text, error, time.time() + (5 if error else 3.5))

    def push(self, modal):
        self.modals.append(modal)

    def pop(self, modal=None):
        if modal is None:
            if self.modals:
                self.modals.pop()
        elif modal in self.modals:
            self.modals.remove(modal)

    def confirm(self, title, lines, on_yes, yes="Yes", danger=False):
        self.push(Confirm(title, lines, on_yes, yes=yes, danger=danger))

    def checkpoint(self, label):
        self.b.checkpoint(label)

    def mutate(self, label, fn, *args):
        self.checkpoint(label)
        try:
            fn(*args)
        except ValueError as e:
            self.b.undo()
            self.b.redo_stack.clear()
            self.notify(str(e), error=True)
        self.refresh()

    def save_collapsed(self):
        self.b.set("collapsed", json.dumps(sorted(self.collapsed)))

    def default_account(self):
        accts = [a for a in self.b.accounts(include_closed=False) if a["on_budget"]] or self.b.accounts(False)
        return accts[0]["id"] if accts else None

    def go(self, view, account_id=None):
        self.view = view
        self.account_id = account_id
        self.focus = "main"
        self.assign_edit = None
        self.refresh()

    def open_register(self, account_id, filter_="", category=None):
        self.go("account", account_id)
        self.reg_filter = filter_
        self.reg_cat = category
        self.reg_sel = 0
        self.reg_top = 0

    def select_txn(self, tid):
        for i, d in enumerate(self.register_rows()):
            if d["id"] == tid:
                self.reg_sel = i
                return

    # ── main loop ────────────────────────────────────────────────────────
    def run(self):
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.scr.keypad(True)
        self.scr.timeout(1000)
        n = self.b.process_scheduled()
        if n:
            self.refresh()
            self.notify(f"Entered {n} scheduled transaction{'s' if n != 1 else ''} that came due")
        if self.b.is_new:
            self.onboarding()
        while self.running:
            self.draw()
            try:
                k = self.scr.get_wch()
            except curses.error:
                if self.toast and time.time() > self.toast[2]:
                    self.toast = None
                continue
            key = keyname(k)
            if key is None:
                continue
            if key == "resize":
                curses.update_lines_cols()
                continue
            try:
                self.handle(key)
            except ValueError as e:
                self.notify(str(e), error=True)
            except Exception as e:  # never lose the session to a bug; log it instead
                self.log_error(e)

    def log_error(self, e):
        import os
        import traceback
        path = os.path.join(os.path.dirname(os.path.abspath(self.b.path)), "error.log")
        with open(path, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + "".join(traceback.format_exception(e)) + "\n")
        self.notify(f"Something went wrong ({type(e).__name__}: {e}). Details in {path}", error=True)

    def handle(self, k):
        if self.modals:
            self.modals[-1].handle(k, self)
            return
        if self.assign_edit:
            self.handle_assign_edit(k)
            return
        if self.filter_input is not None:
            self.handle_filter(k)
            return
        if k == "q":
            self.running = False
        elif k == "?" or k == "f1":
            self.push(TextView("Keyboard shortcuts", HELP, width=76))
        elif k in (":", "ctrl-p"):
            self.palette()
        elif k == "u":
            label = self.b.undo()
            self.refresh()
            self.notify(f"Undid {label}" if label else "Nothing to undo", error=not label)
        elif k in ("U", "ctrl-r"):
            label = self.b.redo()
            self.refresh()
            self.notify(f"Redid {label}" if label else "Nothing to redo", error=not label)
        elif k == "tab" and self.show_side:
            self.focus = "side" if self.focus == "main" else "main"
            if self.focus == "side":
                self.side_sel = self.side_active_index()
        elif k == "b":
            self.show_side = not self.show_side
            self.focus = "main"
        elif k == "1":
            self.go("budget")
        elif k == "2":
            self.go("reports")
        elif k == "3":
            self.open_register(None)
        elif k == "4":
            self.go("scheduled")
        elif k == "5":
            self.go("plan")
        elif k in ("ctrl-g",) or (k == "g" and self.focus == "side"):
            self.goto_account()
        elif self.focus == "side":
            self.handle_side(k)
        elif self.view == "budget":
            self.handle_budget(k)
        elif self.view == "account":
            self.handle_register(k)
        elif self.view == "reports":
            self.handle_reports(k)
        elif self.view == "scheduled":
            self.handle_scheduled(k)
        elif self.view == "plan":
            self.handle_plan(k)

    # ── drawing ──────────────────────────────────────────────────────────
    def draw(self):
        p = self.p
        self.scr.erase()
        H, W = p.h, p.w
        if H < 16 or W < 70:
            p.put(H // 2, 0, center(f"Make the terminal at least 70×16 (now {W}×{H})", W), "warn")
            self.scr.refresh()
            return
        self.draw_header(W)
        body_y, body_h = 3, H - 4
        side = self.show_side and W >= 90
        mx = 0
        if side:
            self.draw_sidebar(body_y, 0, body_h, SIDE_W)
            p.vline(body_y - 1, SIDE_W, body_h + 1)
            p.put(body_y - 1, SIDE_W, "┬", "border")
            mx = SIDE_W + 1
        mw = W - mx
        if self.view == "budget":
            self.draw_budget(body_y, mx, body_h, mw)
        elif self.view == "account":
            self.draw_register(body_y, mx, body_h, mw)
        elif self.view == "reports":
            self.draw_reports(body_y, mx, body_h, mw)
        elif self.view == "scheduled":
            self.draw_scheduled(body_y, mx, body_h, mw)
        elif self.view == "plan":
            self.draw_plan(body_y, mx, body_h, mw)
        self.draw_status(H - 1, W)
        for m in self.modals:
            m.draw(p, self)
        self.scr.noutrefresh()
        curses.doupdate()

    def draw_header(self, W):
        p, mv = self.p, self.mv
        p.fill(0, 0, 2, W, "header")
        x = p.put(0, 1, " ◆ ", "header_b") + 1
        x += p.put(0, x, "Finance Budget", "header_b")
        if W >= 110:
            x += p.put(0, x, "  │  ", "header_dim")
            p.put(0, x, clip(self.b.get("name", "My Budget"), min(30, W // 2 - x - 14)), "header")
        # month navigation (budget and reports)
        if self.view in ("budget", "reports", "plan"):
            label = month_label(self.month)
            s = f"‹  {label}  ›"
            mx = (W - width(s)) // 2
            p.put(0, mx, "‹", "header_dim")
            p.put(0, mx + 3, label, "header_b")
            p.put(0, mx + width(s) - 1, "›", "header_dim")
            arrows = "[ ]" if self.view == "plan" else "← →"
            sub = "this month" if self.month == this_month() else f"{arrows} to change · . for today"
            p.put(1, (W - width(sub)) // 2, sub, "header_dim")
        # left sub-line
        aom = self.b.age_of_money()
        info = f"Age of Money {aom} day{'s' if aom != 1 else ''}" if aom is not None else "Age of Money: not enough data"
        sx = 4
        sx += p.put(1, sx, info, "header_dim")
        if mv.uncategorized:
            p.put(1, sx + 3, f"⚠ {mv.uncategorized} need a category", "header_b")
        # Ready to Assign box (top right, two rows tall)
        rta = mv.rta
        style = "rta_pos" if rta > 0 else "rta_neg" if rta < 0 else "rta_zero"
        amt = fmt(rta)
        sub = "Ready to Assign" if rta >= 0 else "Assigned too much"
        if rta == 0:
            sub = "All money assigned"
        bw = max(width(amt), width(sub)) + 6
        bx = W - bw - 1
        p.put(0, bx, center(amt, bw), style)
        p.put(1, bx, center(sub, bw), style)
        p.hline(2, 0, W)

    def sidebar_items(self):
        accts = self.b.accounts()
        on = [a for a in accts if a["on_budget"] and not a["closed"]]
        off = [a for a in accts if not a["on_budget"] and not a["closed"]]
        closed = [a for a in accts if a["closed"]]
        items = [("nav", "budget", "◈  Budget", None),
                 ("nav", "reports", "◔  Reports", None),
                 ("nav", "scheduled", "↻  Scheduled", len(self.b.scheduled()) or None),
                 ("nav", "all", "≡  All Accounts", None),
                 ("nav", "plan", "%  70/20/10 Plan", None),
                 ("gap", None, "", None)]
        items.append(("head", None, "BUDGET", sum(a["balance"] for a in on)))
        items += [("acct", a["id"], a["name"], a["balance"]) for a in on]
        if not on:
            items.append(("hint", None, "n to add an account", None))
        if off:
            items.append(("gap", None, "", None))
            items.append(("head", None, "TRACKING", sum(a["balance"] for a in off)))
            items += [("acct", a["id"], a["name"], a["balance"]) for a in off]
        if closed:
            items.append(("gap", None, "", None))
            items.append(("head", None, "CLOSED", None))
            items += [("acct", a["id"], a["name"], a["balance"]) for a in closed]
        return items

    def side_active_index(self):
        for i, (kind, id_, _, _) in enumerate(self.sidebar_items()):
            if kind == "nav" and (id_ == self.view or (id_ == "all" and self.view == "account" and self.account_id is None)):
                return i
            if kind == "acct" and self.view == "account" and id_ == self.account_id:
                return i
        return 0

    def draw_sidebar(self, y, x, h, w):
        p, t = self.p, self.t
        items = self.sidebar_items()
        active = self.side_active_index()
        focused = self.focus == "side" and not self.modals
        top = max(0, self.side_sel - h + 2) if focused else 0
        for i, (kind, id_, label, val) in enumerate(items[top: top + h]):
            idx = i + top
            ry = y + i
            if kind == "gap":
                continue
            if kind == "hint":
                p.put(ry, x + 4, label, "faint")
                continue
            if kind == "head":
                p.put(ry, x + 2, label, "side_head")
                if val is not None:
                    s = fmt(val)
                    p.put(ry, x + w - width(s) - 2, s, "neg" if val < 0 else "dim")
                continue
            cur = focused and idx == self.side_sel
            act = idx == active
            base = "side_sel" if cur else None

            def A(name):
                return t["side_sel"] if cur else t[name]

            if cur:
                p.put(ry, x, " " * w, "side_sel")
            p.put(ry, x, "▌" if act else " ", A("accent_b"))
            indent = 2 if kind == "nav" else 4
            amt = ""
            if kind == "acct":
                amt = fmt(val)
            elif val:
                amt = str(val)
            lw = w - indent - width(amt) - 3
            p.put(ry, x + indent, ljust(label, lw), A("title" if act else "normal"))
            if amt:
                p.put(ry, x + w - width(amt) - 2, amt, A("neg" if kind == "acct" and val < 0 else "dim"))
        self.side_items_cache = items

    def status_hints(self):
        if self.assign_edit:
            return [("Enter", "save"), ("Tab/↓", "save & next"), ("↑", "save & prev"), ("Esc", "cancel"),
                    ("+50 -20", "adjust")]
        if self.filter_input is not None:
            return [("type", "filter"), ("Enter", "keep"), ("Esc", "clear")]
        if self.focus == "side":
            return [("↑↓", "move"), ("Enter", "open"), ("n", "add account"), ("e", "edit"),
                    ("x", "close/reopen"), ("D", "delete"), ("Tab", "main panel"), ("?", "help")]
        if self.view == "budget":
            return [("Enter", "assign"), ("m", "move"), ("t", "target"), ("A", "auto-assign"), ("←→", "month"),
                    ("n", "category"), ("Tab", "sidebar"), (":", "commands"), ("?", "help")]
        if self.view == "account":
            h = [("n", "new"), ("e", "edit"), ("d", "delete"), ("c", "clear"), ("/", "filter"), ("i", "import")]
            if self.account_id:
                h.append(("R", "reconcile"))
            return h + [("Tab", "sidebar"), ("?", "help")]
        if self.view == "reports":
            return [("←→", "report"), ("[ ]", "month"), ("r", "range"), ("j/k", "scroll"), ("?", "help")]
        if self.view == "scheduled":
            return [("n", "new"), ("e", "edit"), ("s", "enter now"), ("d", "delete"), ("?", "help")]
        if self.view == "plan":
            return [("↑↓", "bucket"), ("←→", "±1%"), ("< >", "±5%"), ("Enter", "edit"), ("i", "income"),
                    ("0", "reset"), ("[ ]", "month"), ("?", "help")]
        return []

    def draw_status(self, y, W):
        p = self.p
        p.put(y, 0, " " * W, "status")
        if self.toast and time.time() > self.toast[2]:
            self.toast = None
        if self.toast:
            text, err, _ = self.toast
            p.put(y, 0, " " + clip(("✗ " if err else "✓ ") + text, W - 2) + " ", "toast_err" if err else "toast")
            return
        x = 1
        for key, label in self.status_hints():
            need = width(key) + width(label) + 4
            if x + need > W - 1:
                break
            x += p.put(y, x, f" {key} ", "key")
            x += p.put(y, x, f" {label}  ", "status")
        undo = len(self.b.undo_stack)
        if undo and x < W - 14:
            s = f"u undo ({undo})"
            p.put(y, W - width(s) - 2, s, "status")

    # ── sidebar keys ─────────────────────────────────────────────────────
    def handle_side(self, k):
        items = self.sidebar_items()
        selectable = [i for i, it in enumerate(items) if it[0] in ("nav", "acct")]
        if self.side_sel not in selectable:
            self.side_sel = selectable[0]
        pos = selectable.index(self.side_sel)
        kind, id_ = items[self.side_sel][:2]
        acct = self.b.account(id_) if kind == "acct" else None
        if k in ("down", "j"):
            self.side_sel = selectable[min(len(selectable) - 1, pos + 1)]
        elif k in ("up", "k"):
            self.side_sel = selectable[max(0, pos - 1)]
        elif k in ("enter", "right", "l"):
            if kind == "nav":
                if id_ == "all":
                    self.open_register(None)
                else:
                    self.go(id_)
            else:
                self.open_register(id_)
        elif k == "esc":
            self.focus = "main"
        elif k in ("n", "a"):
            self.dlg_new_account()
        elif k == "e" and acct:
            self.dlg_edit_account(acct)
        elif k == "x" and acct:
            self.dlg_close_account(acct)
        elif k == "D" and acct:
            self.dlg_delete_account(acct)

    # ── reports keys ─────────────────────────────────────────────────────
    def handle_reports(self, k):
        from ..money import month_add
        if k in ("right", "l"):
            self.rep_tab = (self.rep_tab + 1) % len(TABS)
            self.rep_top = 0
        elif k in ("left", "h"):
            self.rep_tab = (self.rep_tab - 1) % len(TABS)
            self.rep_top = 0
        elif k in ("s", "i", "w"):
            self.rep_tab = "siw".index(k)
            self.rep_top = 0
        elif k == "[":
            self.set_month(month_add(self.month, -1))
        elif k == "]":
            self.set_month(month_add(self.month, 1))
        elif k == ".":
            self.set_month(this_month())
        elif k == "r":
            self.rep_range = (self.rep_range + 1) % len(RANGES)
        elif k in ("down", "j"):
            self.rep_top += 1
        elif k in ("up", "k"):
            self.rep_top = max(0, self.rep_top - 1)

    # ── navigation helpers ───────────────────────────────────────────────
    def goto_account(self):
        items = [("budget", "Budget", "1"), ("reports", "Reports", "2"), ("all", "All Accounts", "3"),
                 ("scheduled", "Scheduled", "4"), ("plan", "70/20/10 Plan", "5")]
        for a in self.b.accounts():
            items.append((a["id"], a["name"], fmt(a["balance"]) + (" · closed" if a["closed"] else "")))

        def pick(v):
            if v == "all":
                self.open_register(None)
            elif isinstance(v, str):
                self.go(v)
            else:
                self.open_register(v)

        self.push(Picker("Go to", items, pick, width=56))

    def palette(self):
        cur = self.bud_current() if self.view == "budget" else (None, None)
        cat = cur[1] if cur and cur[0] == "c" else None
        cmds = [
            (lambda: self.dlg_transaction(None), "New transaction", "n"),
            (self.dlg_new_account, "Add account", ""),
            (self.dlg_move_money, "Move money", "m"),
            (lambda: self.dlg_auto_assign(cat), "Auto-assign…", "A"),
            (self.dlg_new_category, "New category", "n"),
            (self.dlg_new_group, "New category group", "N"),
            (self.dlg_import, "Import bank file (CSV / OFX)", "i"),
            (self.dlg_export, "Export all transactions to CSV", ""),
            (lambda: self.dlg_scheduled(None), "Schedule a transaction", ""),
            (self.goto_account, "Go to account…", "ctrl-g"),
            (lambda: self.go("budget"), "Budget", "1"),
            (lambda: self.go("reports"), "Reports", "2"),
            (lambda: self.open_register(None), "All accounts", "3"),
            (lambda: self.go("scheduled"), "Scheduled transactions", "4"),
            (lambda: self.go("plan"), "70/20/10 plan", "5"),
            (lambda: self.handle("u"), "Undo", "u"),
            (lambda: self.handle("U"), "Redo", "U"),
            (lambda: setattr(self, "show_hidden", not self.show_hidden) or self.refresh(), "Toggle hidden categories", "S"),
            (lambda: setattr(self, "show_side", not self.show_side), "Toggle sidebar", "b"),
            (self.dlg_settings, "Budget settings (name, currency)", ""),
            (lambda: self.push(TextView("Keyboard shortcuts", HELP, width=76)), "Help", "?"),
            (lambda: setattr(self, "running", False), "Quit", "q"),
        ]
        if cat:
            cmds.insert(2, (lambda: self.dlg_target(cat), f"Set target for {cat.name}", "t"))
        if self.view == "account" and self.account_id:
            cmds.insert(1, (lambda: self.dlg_reconcile(self.account_id), "Reconcile this account", "R"))
        self.push(Picker("Commands", [(f, label, key) for f, label, key in cmds], lambda f: f(), width=60))

    # ── first run ────────────────────────────────────────────────────────
    def onboarding(self):
        from ..demo import seed_demo

        def fresh():
            self.b.seed_default_categories()
            self.b.set("onboarded", "1")
            self.refresh()
            self.dlg_new_account()

        def demo():
            seed_demo(self.b)
            self.refresh()
            self.notify("Demo budget loaded. Look around! (? for keys)")

        def empty():
            self.b.set("onboarded", "1")
            self.refresh()
            self.dlg_new_account()

        items = [(fresh, "Start my budget with suggested categories", "recommended"),
                 (empty, "Start with a blank budget", ""),
                 (demo, "Explore with demo data", "")]
        self.push(Picker("Welcome to Finance Budget", items, lambda f: f(), width=66,
                         info=f"All data stays on this machine in {self.b.path}"))
