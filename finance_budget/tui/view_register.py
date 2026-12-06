"""Account registers (single account or all accounts) and scheduled transactions."""
from __future__ import annotations

import datetime as dt

from ..model import ACCOUNT_LABEL, CREDIT_TYPES, FREQ_LABEL
from ..money import fmt
from .term import clip, ljust, rjust, width
from .widgets import TextInput

CLEARED = {"u": ("○", "dim"), "c": ("●", "pos"), "r": ("◉", "reconciled")}


class RegisterView:
    # ── data ─────────────────────────────────────────────────────────────
    def register_rows(self):
        """Newest-first rows: dicts with the txn plus running balance."""
        key = (self.b.version, self.account_id, self.reg_filter, self.reg_cat)
        if self._reg_cache and self._reg_cache[0] == key:
            return self._reg_cache[1]
        txns = self.b.transactions(self.account_id)
        splits = self.b.splits()
        out = []
        bal = 0
        for t in txns:
            bal += t["amount"]
            d = dict(t)
            d["running"] = bal
            d["splits"] = splits.get(t["id"], [])
            out.append(d)
        out.reverse()
        if self.reg_cat:
            cid = self.reg_cat[0]
            out = [d for d in out if d["category_id"] == cid or any(s["category_id"] == cid for s in d["splits"])]
        f = self.reg_filter.strip().lower()
        if f:
            def text(d):
                parts = [d["payee"], d["category_name"] or "", d["memo"], d["account_name"],
                         d["transfer_name"] or "", fmt(abs(d["amount"])), d["date"]]
                parts += [s["category_name"] or "" for s in d["splits"]]
                parts += [self.category_text(d)[0], self.payee_text(d)]
                return " ".join(parts).lower()
            out = [d for d in out if all(w in text(d) for w in f.split())]
        self._reg_cache = (key, out)
        return out

    def reg_current(self):
        rows = self.register_rows()
        if not rows:
            return None
        self.reg_sel = max(0, min(self.reg_sel, len(rows) - 1))
        return rows[self.reg_sel]

    def payee_text(self, d):
        if d["transfer_account_id"]:
            return f"⇄ {d['transfer_name'] or '?'}"
        return d["payee"]

    def category_text(self, d):
        if d["splits"]:
            names = ", ".join(s["category_name"] or "?" for s in d["splits"])
            return (f"⑂ Split · {names}", "accent")
        if d["category_id"] == self.b.rta_id:
            return ("Ready to Assign", "pos")
        if d["category_name"]:
            return (d["category_name"], "normal")
        if d["transfer_account_id"] and d["on_budget"]:
            other = self.b.account(d["transfer_account_id"])
            if other and other["on_budget"]:
                return ("", "dim")
        if d["kind"] == "starting" or not d["on_budget"]:
            return ("", "dim")
        return ("⚠ Needs a category", "warn")

    # ── drawing ──────────────────────────────────────────────────────────
    def draw_register(self, y, x, h, w):
        p, t = self.p, self.t
        single = self.account_id is not None
        acct = self.b.account(self.account_id) if single else None
        if single and not acct:
            self.account_id = None
            single = False
        # header block
        title = acct["name"] if single else "All Accounts"
        p.put(y, x + 1, title, "title")
        sub = ACCOUNT_LABEL.get(acct["type"], "") if single else "Every transaction, newest first"
        if single and not acct["on_budget"]:
            sub += " · off budget"
        if single and acct["closed"]:
            sub += " · closed"
        p.put(y + 1, x + 1, sub, "dim")
        if single:
            items = [("Cleared", acct["cleared_balance"]), ("Uncleared", acct["uncleared_balance"]),
                     ("Working Balance", acct["balance"])]
        else:
            accts = self.b.accounts(include_closed=False)
            items = [("Cleared", sum(a["cleared_balance"] for a in accts if a["on_budget"])),
                     ("Uncleared", sum(a["uncleared_balance"] for a in accts if a["on_budget"])),
                     ("Budget accounts", sum(a["balance"] for a in accts if a["on_budget"]))]
        cx = x + w - 1
        for i, (label, v) in enumerate(reversed(items)):
            s = fmt(v)
            cw_ = max(width(s), width(label))
            cx -= cw_
            p.put(y, cx + cw_ - width(s), s, "neg" if v < 0 else "accent_b" if i == 0 else "normal")
            p.put(y + 1, cx + cw_ - width(label), label, "dim")
            if i < len(items) - 1:
                cx -= 3
                p.put(y, cx, " " + ("=" if i == 0 else "+") + " ", "faint")
        info_y = y + 2
        if single:
            extra = []
            last = self.b.get(f"reconciled:{acct['id']}")
            extra.append(f"Last reconciled {last}" if last else "Never reconciled · R to reconcile")
            if acct["type"] in CREDIT_TYPES:
                cc = next((c for c in self.mv.by_id.values() if c.cc_account_id == acct["id"]), None)
                if cc:
                    extra.append(f"Payment available {fmt(cc.m.available)}")
            p.put(info_y, x + 1, clip("  ·  ".join(extra), w - 2), "faint")
        if self.reg_cat and self.filter_input is None:
            fx = x + max(1, w // 2)
            p.put(info_y, fx, "Category ", "accent")
            more = f" + \"{self.reg_filter}\"" if self.reg_filter else ""
            p.put(info_y, fx + 9, clip(self.reg_cat[1] + more + "   (Esc clears)", w - (fx - x) - 10), "normal")
        elif self.reg_filter or self.filter_input is not None:
            fx = x + max(1, w // 2)
            label = "Filter "
            p.put(info_y, fx, label, "accent")
            if self.filter_input is not None:
                self.filter_input.draw(p, info_y, fx + len(label), w - (fx - x) - len(label) - 1, "input", True)
            else:
                p.put(info_y, fx + len(label), clip(self.reg_filter + "   (Esc clears)", w - (fx - x) - 8), "normal")
        y0 = y + 4
        # columns
        narrow = w < 100
        acct_w = 0 if single else (10 if narrow else 14)
        bal_w = 13 if single else 0
        fixed = [("date", 10), ("out", 11), ("in", 11), ("clr", 1)]
        if acct_w:
            fixed.append(("account", acct_w))
        if bal_w:
            fixed.append(("balance", bal_w))
        n_cols = len(fixed) + (2 if narrow else 3)
        flex = max(24, w - sum(c for _, c in fixed) - n_cols - 1)
        if narrow:
            pw = flex // 2
            cw2, mw = flex - pw, 0
        else:
            pw = cw2 = int(flex * 0.36)
            mw = flex - pw - cw2
        spec = [("date", "DATE", 10, "l"), ("account", "ACCOUNT", acct_w, "l"), ("payee", "PAYEE", pw, "l"),
                ("cat", "CATEGORY", cw2, "l"), ("memo", "MEMO", mw, "l"), ("out", "OUTFLOW", 11, "r"),
                ("in", "INFLOW", 11, "r"), ("balance", "BALANCE", bal_w, "r"), ("clr", "", 1, "l")]
        spec = [c for c in spec if c[2] > 0]
        pos, wid = {}, {}
        cx = x + 1
        for key, name, cwid, al in spec:
            pos[key], wid[key] = cx, cwid
            p.put(y0, cx, rjust(name, cwid) if al == "r" else ljust(name, cwid), "side_head")
            cx += cwid + 1
        p.hline(y0 + 1, x, w)
        rows = self.register_rows()
        body_y, body_h = y0 + 2, h - (y0 + 2 - y)
        if not rows:
            msg = "No matching transactions." if self.reg_filter or self.reg_cat else "No transactions yet. Press n to add one, or i to import a bank file."
            p.put(body_y + 1, x + 3, msg, "dim")
            return
        if self.reg_sel < self.reg_top:
            self.reg_top = self.reg_sel
        if self.reg_sel >= self.reg_top + body_h:
            self.reg_top = self.reg_sel - body_h + 1
        self.reg_top = max(0, min(self.reg_top, max(0, len(rows) - body_h)))
        today = dt.date.today().isoformat()
        focused = self.focus == "main" and not self.modals
        for i in range(body_h):
            j = self.reg_top + i
            if j >= len(rows):
                break
            d = rows[j]
            ry = body_y + i
            sel = j == self.reg_sel
            bg = "sel" if sel and focused else "sel_dim" if sel else None
            future = d["date"] > today

            def A(name):
                if future and name in ("normal",):
                    name = "future"
                return t.on(name, bg) if bg else t[name]

            if bg:
                p.put(ry, x, " " * w, A("normal"))
            p.put(ry, pos["date"], d["date"], A("dim") if not future else A("future"))
            if "account" in pos:
                p.put(ry, pos["account"], ljust(d["account_name"], wid["account"]), A("dim"))
            p.put(ry, pos["payee"], ljust(self.payee_text(d), wid["payee"]),
                  A("accent") if d["transfer_account_id"] else A("normal"))
            ctext, cattr = self.category_text(d)
            p.put(ry, pos["cat"], ljust(ctext, wid["cat"]), A(cattr))
            if "memo" in pos:
                p.put(ry, pos["memo"], ljust(d["memo"], wid["memo"]), A("dim"))
            amt = d["amount"]
            p.put(ry, pos["out"], rjust(fmt(-amt) if amt < 0 else "", 11), A("normal"))
            p.put(ry, pos["in"], rjust(fmt(amt) if amt > 0 else "", 11), A("pos"))
            if "balance" in pos:
                p.put(ry, pos["balance"], rjust(fmt(d["running"]), bal_w), A("neg") if d["running"] < 0 else A("dim"))
            ch, cattr = CLEARED[d["cleared"]]
            p.put(ry, pos["clr"], ch, A(cattr))
        if len(rows) > body_h:
            self.scrollbar(body_y, x + w - 1, body_h, self.reg_top, len(rows))

    # ── keys ─────────────────────────────────────────────────────────────
    def handle_register(self, k):
        rows = self.register_rows()
        n = len(rows)
        d = self.reg_current()
        if k in ("down", "j"):
            self.reg_sel = min(n - 1, self.reg_sel + 1)
        elif k in ("up", "k"):
            self.reg_sel = max(0, self.reg_sel - 1)
        elif k == "pgdn":
            self.reg_sel = min(n - 1, self.reg_sel + 20)
        elif k == "pgup":
            self.reg_sel = max(0, self.reg_sel - 20)
        elif k in ("home", "g"):
            self.reg_sel = 0
        elif k in ("end", "G"):
            self.reg_sel = max(0, n - 1)
        elif k in ("n", "a"):
            self.dlg_transaction(None)
        elif k in ("enter", "e") and d:
            self.dlg_transaction(d)
        elif k == "y" and d:
            self.dlg_transaction(d, duplicate=True)
        elif k in ("d", "delete") and d:
            self.dlg_delete_txn(d)
        elif k == "c" and d:
            self.checkpoint("clear")
            self.b.set_cleared(d["id"], "u" if d["cleared"] != "u" else "c")
            self.refresh()
        elif k == "R" and self.account_id:
            self.dlg_reconcile(self.account_id)
        elif k == "/":
            self.filter_input = TextInput(self.reg_filter)
        elif k == "esc" and (self.reg_filter or self.reg_cat):
            self.reg_filter = ""
            self.reg_cat = None
            self.reg_sel = 0
        elif k == "i":
            self.dlg_import()
        elif k == "E" and self.account_id:
            self.dlg_edit_account(self.b.account(self.account_id))

    def handle_filter(self, k):
        if k in ("enter",):
            self.filter_input = None
        elif k == "esc":
            self.filter_input = None
            self.reg_filter = ""
        else:
            self.filter_input.handle(k)
            self.reg_filter = self.filter_input.value
        self.reg_sel = 0

    # ── scheduled ────────────────────────────────────────────────────────
    def draw_scheduled(self, y, x, h, w):
        p, t = self.p, self.t
        p.put(y, x + 1, "Scheduled", "title")
        p.put(y + 1, x + 1, "Recurring transactions are entered automatically on their date.", "dim")
        rows = self.b.scheduled()
        y0 = y + 3
        pw = max(14, w - 10 - 18 - 16 - 22 - 13 - 8)
        cols = [("NEXT", 10), ("FREQUENCY", 17), ("ACCOUNT", 15), ("PAYEE", pw), ("CATEGORY", 21), ("AMOUNT", 13)]
        cx = x + 1
        pos = []
        for name, cwid in cols:
            pos.append(cx)
            p.put(y0, cx, rjust(name, cwid) if name == "AMOUNT" else ljust(name, cwid), "side_head")
            cx += cwid + 1
        p.hline(y0 + 1, x, w)
        if not rows:
            p.put(y0 + 3, x + 3, "Nothing scheduled. Press n to schedule a bill or paycheck.", "dim")
            return
        self.sch_sel = max(0, min(self.sch_sel, len(rows) - 1))
        focused = self.focus == "main" and not self.modals
        for i, s in enumerate(rows[: h - 5]):
            ry = y0 + 2 + i
            sel = i == self.sch_sel
            bg = "sel" if sel and focused else "sel_dim" if sel else None

            def A(name):
                return t.on(name, bg) if bg else t[name]

            if bg:
                p.put(ry, x, " " * w, A("normal"))
            payee = f"⇄ {s['transfer_name']}" if s["transfer_account_id"] else s["payee"]
            cat = "Ready to Assign" if s["category_id"] == self.b.rta_id else (s["category_name"] or "")
            vals = [(s["next_date"], "normal"), (FREQ_LABEL.get(s["frequency"], s["frequency"]), "dim"),
                    (s["account_name"], "dim"), (payee, "accent" if s["transfer_account_id"] else "normal"),
                    (cat, "normal")]
            for (v, a), px, (_, cwid) in zip(vals, pos, cols):
                p.put(ry, px, ljust(v, cwid), A(a))
            amt = s["amount"]
            p.put(ry, pos[-1], rjust(fmt(amt), 13), A("pos" if amt > 0 else "normal"))

    def handle_scheduled(self, k):
        rows = self.b.scheduled()
        cur = rows[self.sch_sel] if rows and self.sch_sel < len(rows) else None
        if k in ("down", "j"):
            self.sch_sel = min(len(rows) - 1, self.sch_sel + 1)
        elif k in ("up", "k"):
            self.sch_sel = max(0, self.sch_sel - 1)
        elif k in ("n", "a"):
            self.dlg_scheduled(None)
        elif k in ("enter", "e") and cur:
            self.dlg_scheduled(cur)
        elif k in ("d", "delete") and cur:
            self.confirm("Delete scheduled transaction",
                         [f"{cur['payee'] or cur['transfer_name']} · {fmt(cur['amount'])} · {FREQ_LABEL[cur['frequency']]}"],
                         lambda: self.mutate("delete schedule", self.b.delete_scheduled, cur["id"]),
                         yes="Delete", danger=True)
        elif k == "s" and cur:
            self.mutate("enter scheduled", self.b.enter_scheduled, cur["id"])
            self.notify(f"Entered {cur['payee'] or 'transfer'} for {cur['next_date']}")
