"""All the forms and pickers the app opens."""
from __future__ import annotations

import datetime as dt
import os

from .. import importer, money
from ..model import ACCOUNT_TYPES, CREDIT_TYPES, FREQUENCIES, GOAL_TYPES
from ..money import fmt, parse_amount, parse_date, to_input
from .term import clip, ljust, rjust, width
from .widgets import Checklist, Confirm, Field, Form, Modal, Picker

CLEARED_OPTS = [("u", "○ Uncleared"), ("c", "● Cleared"), ("r", "◉ Reconciled")]


class SplitEditor(Modal):
    """Edit the lines of a split transaction."""

    def __init__(self, app, lines, total, on_done):
        self.app = app
        self.lines = [list(l) for l in lines] or [[None, total, ""]]
        self.total = total
        self.on_done = on_done
        self.sel = 0

    def handle(self, k, app):
        n = len(self.lines)
        if k == "esc":
            app.pop(self)
        elif k in ("down", "j"):
            self.sel = min(n - 1, self.sel + 1)
        elif k in ("up", "k"):
            self.sel = max(0, self.sel - 1)
        elif k in ("n", "a"):
            remaining = self.total - sum(l[1] for l in self.lines)
            self.lines.append([None, remaining, ""])
            self.sel = len(self.lines) - 1
            self.edit_line(app)
        elif k in ("enter", "e") and self.lines:
            self.edit_line(app)
        elif k in ("d", "delete") and n > 1:
            self.lines.pop(self.sel)
            self.sel = min(self.sel, len(self.lines) - 1)
        elif k in ("s", "ctrl-s"):
            if len(self.lines) < 2:
                return
            if any(l[0] is None for l in self.lines):
                return
            app.pop(self)
            self.on_done([tuple(l) for l in self.lines])

    def edit_line(self, app):
        line = self.lines[self.sel]
        amt = line[1]

        def submit(f, app_):
            cat = f["category"].value
            if cat is None:
                return "Pick a category"
            line[0] = cat
            line[1] = parse_amount(f["inflow"].text) - parse_amount(f["outflow"].text)
            line[2] = f["memo"].text
            return None

        app.push(Form("Split line", [
            Field("category", "Category", "combo", app.b.category_name(line[0]) if line[0] else "",
                  options=app.category_options(include_split=False)),
            Field("memo", "Memo", value=line[2]),
            Field("outflow", "Outflow", "money", to_input(-amt) if amt < 0 else ""),
            Field("inflow", "Inflow", "money", to_input(amt) if amt > 0 else ""),
        ], submit, width=60))

    def draw(self, p, app):
        y, x, h, w = self.frame(p, len(self.lines) + 9, 76, "Split transaction")
        p.put(y + 2, x + 3, ljust("CATEGORY", 26) + ljust("MEMO", 20) + rjust("OUTFLOW", 11) + rjust("INFLOW", 11),
              "modal_dim")
        for i, (cid, amt, memo) in enumerate(self.lines):
            sel = i == self.sel
            attr = "modal_sel" if sel else "modal"
            name = app.b.category_name(cid) if cid else "— pick a category —"
            row = (ljust(name, 26) + ljust(memo, 20) + rjust(fmt(-amt) if amt < 0 else "", 11)
                   + rjust(fmt(amt) if amt > 0 else "", 11))
            p.put(y + 3 + i, x + 2, " " + row + " ", attr)
        tot = sum(l[1] for l in self.lines)
        cy = y + 4 + len(self.lines)
        p.put(cy, x + 3, f"Total {fmt(tot)}", "modal_b")
        if self.total and tot != self.total:
            p.put(cy, x + 24, f"Transaction amount will change from {fmt(self.total)}", "modal_dim")
        self.hints(p, y + h - 2, x + 3, w - 6,
                   [("n", "add"), ("Enter", "edit"), ("d", "remove"), ("s", "done"), ("Esc", "cancel")])


class Dialogs:
    # ── option lists ─────────────────────────────────────────────────────
    def category_options(self, include_rta=True, include_split=False, include_cc=True):
        opts = []
        if include_rta:
            opts.append((self.b.rta_id, "Ready to Assign", "Inflow " + fmt(self.mv.rta)))
        for c in self.b.categories():
            if c["system"] == "cc" and not include_cc:
                continue
            if c["hidden"]:
                continue
            row = self.mv.by_id.get(c["id"])
            right = f"{c['group_name']}  {fmt(row.m.available)}" if row else c["group_name"]
            opts.append((c["id"], c["name"], right))
        if include_split:
            opts.append(("split", "Split…", "multiple categories"))
        return opts

    def payee_options(self, account_id):
        opts = []
        for a in self.b.accounts(include_closed=False):
            if a["id"] != account_id:
                opts.append((("transfer", a["id"]), f"Transfer : {a['name']}", "account"))
        for name in self.b.payees():
            opts.append((("payee", name), name, ""))
        return opts

    def account_choices(self, include_closed=False, extra_id=None):
        return [(a["id"], a["name"]) for a in self.b.accounts()
                if include_closed or not a["closed"] or a["id"] == extra_id]

    # ── transactions ─────────────────────────────────────────────────────
    def dlg_transaction(self, d=None, duplicate=False):
        editing = d is not None and not duplicate
        acct_id = d["account_id"] if d else (self.account_id or self.default_account())
        if acct_id is None:
            self.notify("Add an account first (Tab to the sidebar, then n)", error=True)
            return
        amt = d["amount"] if d else 0
        payee = ""
        if d:
            payee = f"Transfer : {d['transfer_name']}" if d["transfer_account_id"] else d["payee"]
        cat_text = ""
        splits = None
        if d:
            if d["splits"]:
                splits = [(s["category_id"], s["amount"], s["memo"]) for s in d["splits"]]
                cat_text = f"Split ({len(splits)})"
            elif d["category_id"]:
                cat_text = self.b.category_name(d["category_id"])
            if d["transfer_account_id"] and not d["category_id"]:
                pair = self.b.txn(d["transfer_txn_id"]) if d["transfer_txn_id"] else None
                if pair and pair["category_id"]:
                    cat_text = self.b.category_name(pair["category_id"])
        date = d["date"] if d and not duplicate else dt.date.today().isoformat()
        fields = [
            Field("account", "Account", "choice", acct_id, options=self.account_choices(extra_id=acct_id)),
            Field("date", "Date", "date", date, hint="t today · y yesterday · +3 · 15 · 10/3 · 2026-10-03"),
            Field("payee", "Payee", "combo", payee, allow_new=True,
                  options=lambda: self.payee_options(form["account"].value)),
            Field("category", "Category", "combo", cat_text,
                  options=self.category_options(include_split=True)),
            Field("memo", "Memo", value=d["memo"] if d else ""),
            Field("outflow", "Outflow", "money", to_input(-amt) if amt < 0 else "", hint="math works: 12.50+3.20"),
            Field("inflow", "Inflow", "money", to_input(amt) if amt > 0 else ""),
            Field("cleared", "Status", "choice", d["cleared"] if d and not duplicate else "u", options=CLEARED_OPTS),
        ]
        fields[3].extra = splits

        def on_change(f, key):
            if key == "payee":
                o = f["payee"].exact()
                if o and o[0][0] == "payee" and not f["category"].text:
                    cid = self.b.last_category_for(o[0][1])
                    if cid:
                        f["category"].input.set(self.b.category_name(cid))
            elif key == "category":
                fld = f["category"]
                if fld.value == "split":
                    total = parse_amount(f["inflow"].text or "0") - parse_amount(f["outflow"].text or "0")

                    def done(lines):
                        fld.extra = lines
                        fld.input.set(f"Split ({len(lines)})")
                        tot = sum(l[1] for l in lines)
                        f["outflow"].input.set(to_input(-tot) if tot < 0 else "")
                        f["inflow"].input.set(to_input(tot) if tot > 0 else "")

                    fld.input.set(f"Split ({len(fld.extra)})" if fld.extra else "")
                    self.push(SplitEditor(self, fld.extra or [], total, done))
                elif fld.extra and not fld.text.startswith("Split ("):
                    fld.extra = None

        def submit(f, app):
            account = f["account"].value
            day = parse_date(f["date"].text)
            amount = parse_amount(f["inflow"].text) - parse_amount(f["outflow"].text)
            if f["inflow"].text.strip() and f["outflow"].text.strip() and parse_amount(f["inflow"].text) and parse_amount(f["outflow"].text):
                return "Fill in outflow or inflow, not both"
            transfer, payee_name = None, f["payee"].text.strip()
            o = f["payee"].exact()
            if o and o[0][0] == "transfer":
                transfer, payee_name = o[0][1], ""
            elif payee_name.lower().startswith("transfer :"):
                return "Pick the transfer account from the list"
            catf = f["category"]
            split_lines = catf.extra if catf.text.startswith("Split (") else None
            cat = None
            if split_lines:
                tot = sum(l[1] for l in split_lines)
                if tot != amount:
                    return f"Split lines total {fmt(tot)} but the amount is {fmt(amount)}"
                if transfer:
                    return "Transfers can't be split"
            elif catf.text.strip():
                cat = catf.value
                if cat is None or cat == "split":
                    return "Pick a category from the list"
            else:
                a = self.b.account(account)
                if amount > 0 and a["on_budget"] and not transfer:
                    cat = self.b.rta_id
            self.checkpoint("edit transaction" if editing else "add transaction")
            tid = self.b.save_transaction(d["id"] if editing else None, account, day, payee_name, cat,
                                          f["memo"].text.strip(), amount, f["cleared"].value, transfer,
                                          split_lines)
            self.refresh()
            self.select_txn(tid)
            msg = ("Saved " if editing else "Added ") + (payee_name or "transfer") + f" · {fmt(amount)}"
            for name, amt in self.b.last_taken:
                msg += f" · {fmt(amt)} → {name}"
            self.notify(msg)
            return None

        title = "Edit transaction" if editing else "New transaction"
        form = Form(title, fields, submit, on_change, width=70)
        form._focus(2)
        self.push(form)

    def dlg_delete_txn(self, d):
        label = self.payee_text(d) or "transaction"
        lines = [f"{d['date']}  {label}  {fmt(d['amount'])}"]
        if d["transfer_account_id"]:
            lines.append("Both sides of the transfer will be removed.")
        self.confirm("Delete transaction", lines,
                     lambda: self.mutate("delete transaction", self.b.delete_transaction, d["id"]),
                     yes="Delete", danger=True)

    # ── budget dialogs ───────────────────────────────────────────────────
    def dlg_move_money(self, c=None):
        mv = self.mv
        from_text, to_text, amount = "", "", ""
        if c and c.m.available < 0:
            to_text, amount = c.name, to_input(-c.m.available)
            if mv.rta > 0:
                from_text = "Ready to Assign"
            title = f"Cover overspending in {c.name}"
        elif c:
            from_text = c.name
            amount = to_input(max(0, c.m.available))
            title = f"Move money from {c.name}"
        else:
            title = "Move money"
        opts = self.category_options()
        fields = [Field("from", "From", "combo", from_text, options=opts),
                  Field("to", "To", "combo", to_text, options=opts),
                  Field("amount", "Amount", "money", amount)]

        def submit(f, app):
            src, dst = f["from"].value, f["to"].value
            amt = parse_amount(f["amount"].text)
            if src is None or dst is None:
                return "Pick both categories from the list"
            if src == dst:
                return "Choose two different categories"
            if amt <= 0:
                return "Enter an amount to move"
            self.checkpoint("move money")
            self.b.move_money(self.month, src, dst, amt)
            self.refresh()
            self.notify(f"Moved {fmt(amt)} → {f['to'].text}")
            return None

        form = Form(title, fields, submit, width=66, submit="Move")
        form._focus(0 if not from_text else 1 if not to_text else 2)
        self.push(form)

    def dlg_target(self, c):
        cat = self.b.category(c.id)
        pct = cat["goal_type"] == "income_pct"
        fields = [Field("type", "Target", "choice", cat["goal_type"], options=GOAL_TYPES),
                  Field("amount", "Amount", "money", to_input(cat["goal_amount"] or 0) if not pct else ""),
                  Field("pct", "Percent", "money", to_input(cat["goal_amount"] or 0) if pct else "",
                        hint="e.g. 25 sets aside 25% of each deposit"),
                  Field("payee", "Deposits from", "text", cat["goal_payee"] or "Stripe",
                        hint="words in the payee or memo, comma-separated"),
                  Field("date", "By date", "date", cat["goal_date"] or "",
                        hint="when you need the full amount")]

        def on_change(f, key):
            kind = f["type"].value
            f["date"].visible = kind == "by_date"
            f["amount"].visible = kind is not None and kind != "income_pct"
            f["pct"].visible = f["payee"].visible = kind == "income_pct"

        def submit(f, app):
            kind = f["type"].value
            date = payee = None
            if kind == "income_pct":
                amt = parse_amount(f["pct"].text)
                payee = f["payee"].text.strip()
                if not 0 < amt <= 10000:
                    return "Enter a percent between 0 and 100"
                if not payee:
                    return "Enter the payee to match (e.g. Stripe)"
            else:
                amt = parse_amount(f["amount"].text) if kind else None
                if kind and amt <= 0:
                    return "Enter a target amount"
            if kind == "by_date":
                date = parse_date(f["date"].text).isoformat()
            self.checkpoint("set target")
            self.b.set_goal(c.id, kind, amt, date, payee)
            self.refresh()
            self.notify("Target removed" if not kind else f"Target set for {c.name}")
            return None

        form = Form(f"Target · {c.name}", fields, submit, on_change, width=68,
                    info=[("Targets tell you how much to assign. ←/→ changes the type.", "modal_dim")])
        on_change(form, "type")
        self.push(form)

    def dlg_auto_assign(self, c=None):
        b, mo, mv = self.b, self.month, self.mv
        items = []
        cats = [r for r in mv.by_id.values()]

        def apply_one(label, func):
            def run():
                self.checkpoint(label)
                func()
                self.refresh()
                self.notify(label)
            return run

        if c:
            items.append((None, c.name, ""))
            opts = []
            if c.goal:
                opts.append(("Underfunded", c.m.assigned + c.goal.underfunded))
            opts += [("Assigned last month", b.assigned_last(mo, c.id)),
                     ("Spent last month", b.spent_last(mo, c.id)),
                     ("Average assigned (3 mo)", b.avg_assigned(mo, c.id)),
                     ("Average spent (3 mo)", b.avg_spent(mo, c.id)),
                     ("Reset available to zero", c.m.assigned - c.m.available),
                     ("Reset assigned to zero", 0)]
            for label, new in opts:
                shown = fmt(new - c.m.assigned, plus=True) if label.startswith("Underfunded") else fmt(new)
                items.append((apply_one(f"{label}: {c.name}",
                                        lambda new=new: b.set_assigned(mo, c.id, new)), label, shown))
        under = [r for r in cats if r.goal and r.goal.underfunded]
        items.append((None, "Whole budget", ""))

        def all_under():
            for r in under:
                b.set_assigned(mo, r.id, r.m.assigned + r.goal.underfunded, commit=False)
            b.changed()

        def all_from(fn):
            def go():
                for r in cats:
                    b.set_assigned(mo, r.id, fn(r), commit=False)
                b.changed()
            return go

        items.append((apply_one("Funded all underfunded targets", all_under),
                      f"Fund all underfunded targets ({len(under)})", fmt(sum(r.goal.underfunded for r in under))))
        items.append((apply_one("Assigned last month's amounts",
                                all_from(lambda r: b.assigned_last(mo, r.id))), "Assigned last month", ""))
        items.append((apply_one("Assigned last month's spending",
                                all_from(lambda r: b.spent_last(mo, r.id))), "Spent last month", ""))
        items.append((apply_one("Assigned 3-month average spending",
                                all_from(lambda r: b.avg_spent(mo, r.id))), "Average spent (3 mo)", ""))
        items.append((apply_one("Reset every category's assigned amount",
                                all_from(lambda r: 0)), "Reset all assigned to zero", ""))
        pk = Picker("Auto-assign", items, lambda fn: fn(), width=62,
                    info=f"Ready to Assign: {fmt(mv.rta)}")
        pk.sel = 1
        self.push(pk)

    def dlg_new_category(self, gid=None):
        groups = [(g["id"], g["name"]) for g in self.b.groups()]
        if not groups:
            self.dlg_new_group(then_category=True)
            return

        def submit(f, app):
            name = f["name"].text.strip()
            if not name:
                return "Give it a name"
            self.checkpoint("new category")
            cid = self.b.add_category(f["group"].value, name)
            self.collapsed.discard(f["group"].value)
            self.refresh()
            self.bud_select("c", cid)
            self.notify(f"Added {name}")
            return None

        self.push(Form("New category", [Field("name", "Name", placeholder="e.g. Pet Food"),
                                        Field("group", "Group", "choice", gid, options=groups)], submit))

    def dlg_new_group(self, then_category=False):
        def submit(f, app):
            name = f["name"].text.strip()
            if not name:
                return "Give it a name"
            self.checkpoint("new group")
            gid = self.b.add_group(name)
            self.refresh()
            self.bud_select("g", gid)
            if then_category:
                self.dlg_new_category(gid)
            return None

        self.push(Form("New category group", [Field("name", "Name", placeholder="e.g. Kids")], submit))

    def dlg_rename(self, kind, r):
        if kind == "c" and r.is_cc:
            self.notify("Rename the credit card account instead", error=True)
            return
        if kind == "g" and r.system:
            self.notify("This group is managed automatically", error=True)
            return

        def submit(f, app):
            name = f["name"].text.strip()
            if not name:
                return "Name can't be empty"
            self.checkpoint("rename")
            (self.b.rename_category if kind == "c" else self.b.rename_group)(r.id, name)
            self.refresh()
            return None

        self.push(Form("Rename", [Field("name", "Name", value=r.name)], submit))

    def dlg_note(self, c):
        def submit(f, app):
            self.checkpoint("note")
            self.b.set_category_note(c.id, f["note"].text.strip())
            self.refresh()
            return None

        self.push(Form(f"Note · {c.name}", [Field("note", "Note", value=c.note, placeholder="anything to remember")],
                       submit, width=72))

    def dlg_move_to_group(self, c):
        items = [(g["id"], g["name"], "current" if g["id"] == c.group_id else "") for g in self.b.groups()]

        def pick(gid):
            self.mutate("move category", self.b.set_category_group, c.id, gid)
            self.bud_select("c", c.id)

        self.push(Picker(f"Move {c.name} to group", items, pick, width=50))

    def dlg_delete_category(self, kind, r):
        if kind == "g":
            if r.system:
                self.notify("This group is managed automatically", error=True)
                return
            if r.cats:
                self.notify("Move or delete the group's categories first", error=True)
                return
            self.confirm("Delete group", [f"Delete the empty group “{r.name}”?"],
                         lambda: self.mutate("delete group", self.b.delete_group, r.id), yes="Delete", danger=True)
            return
        if r.is_cc:
            self.notify("Delete or close the credit card account instead", error=True)
            return
        if not self.b.category_usage(r.id):
            self.confirm("Delete category", [f"Delete “{r.name}”? It has no transactions or money."],
                         lambda: self.mutate("delete category", self.b.delete_category, r.id), yes="Delete",
                         danger=True)
            return
        items = [(c[0], c[1], c[2]) for c in self.category_options(include_rta=False, include_cc=False) if c[0] != r.id]

        def pick(rep):
            self.mutate("delete category", self.b.delete_category, r.id, rep)
            self.notify(f"Deleted {r.name}; its history moved to {self.b.category_name(rep)}")

        self.push(Picker(f"Delete {r.name}", items, pick, width=64,
                         info="It has history. Move its transactions and money to:"))

    # ── accounts ─────────────────────────────────────────────────────────
    def dlg_new_account(self):
        def on_change(f, key):
            t = f["type"].value
            f["balance"].label = "Amount owed" if t in CREDIT_TYPES or t == "liability" else "Balance"

        def submit(f, app):
            name = f["name"].text.strip()
            if not name:
                return "Give the account a name"
            if self.b.account_by_name(name):
                return "You already have an account with that name"
            t = f["type"].value
            bal = parse_amount(f["balance"].text)
            if t in CREDIT_TYPES or t == "liability":
                bal = -abs(bal)
            day = parse_date(f["date"].text)
            self.checkpoint("add account")
            aid = self.b.add_account(name, t, bal, day)
            self.refresh()
            self.open_register(aid)
            self.notify(f"Added {name}" + (" · its starting balance is now Ready to Assign"
                                          if bal > 0 and t not in CREDIT_TYPES and self.b.account(aid)["on_budget"] else ""))
            return None

        form = Form("Add account", [
            Field("name", "Name", placeholder="e.g. Chase Checking"),
            Field("type", "Type", "choice", "checking", options=[(k, l) for k, l, _ in ACCOUNT_TYPES]),
            Field("balance", "Balance", "money", hint="today's balance from your bank"),
            Field("date", "As of", "date", dt.date.today().isoformat()),
        ], submit, on_change, width=64, submit="Add",
            info=[("No bank connection: you enter or import transactions yourself.", "modal_dim")])
        self.push(form)

    def dlg_edit_account(self, a):
        if not a:
            return

        def submit(f, app):
            name = f["name"].text.strip()
            if not name:
                return "Name can't be empty"
            other = self.b.account_by_name(name)
            if other and other["id"] != a["id"]:
                return "Another account already has that name"
            self.checkpoint("edit account")
            self.b.update_account(a["id"], name, f["note"].text.strip())
            self.refresh()
            return None

        self.push(Form(f"Edit {a['name']}", [Field("name", "Name", value=a["name"]),
                                             Field("note", "Note", value=a["note"])], submit))

    def dlg_close_account(self, a):
        if a["closed"]:
            self.mutate("reopen account", self.b.set_account_closed, a["id"], False)
            self.notify(f"Reopened {a['name']}")
            return
        lines = [f"Close {a['name']}? It moves to the Closed section."]
        if a["balance"]:
            lines.append(f"Its balance is {fmt(a['balance'])}; usually you'd transfer that out first.")
        self.confirm("Close account", lines,
                     lambda: self.mutate("close account", self.b.set_account_closed, a["id"], True), yes="Close")

    def dlg_delete_account(self, a):
        n = len(self.b.transactions(a["id"]))
        self.confirm("Delete account", [f"Permanently delete {a['name']} and its {n} transactions?",
                                        "Transfers into other accounts are kept as plain transactions.",
                                        "You can undo with u."],
                     lambda: (self.mutate("delete account", self.b.delete_account, a["id"]), self.go("budget")),
                     yes="Delete", danger=True)

    def dlg_reconcile(self, aid):
        a = self.b.account(aid)

        def submit(f, app):
            actual = parse_amount(f["balance"].text)
            if a["type"] in CREDIT_TYPES or a["type"] == "liability":
                actual = -abs(actual) if f["owed"].value else actual
            diff = actual - a["cleared_balance"]

            def go():
                self.checkpoint("reconcile")
                self.b.reconcile(aid, actual)
                self.refresh()
                self.notify("Reconciled" + (f" with a {fmt(diff)} adjustment" if diff else ""))

            if diff:
                self.confirm("Create adjustment?",
                             [f"Your cleared balance is {fmt(a['cleared_balance'])}, the bank says {fmt(actual)}.",
                              f"Add a {fmt(diff)} adjustment so they match?",
                              "(Or press n and look for a missing transaction first.)"], go, yes="Adjust & reconcile")
            else:
                go()
            return None

        debt = a["type"] in CREDIT_TYPES or a["type"] == "liability"
        fields = [Field("balance", "Bank balance", "money", to_input(abs(a["cleared_balance"]) if debt else a["cleared_balance"]))]
        if debt:
            fields.append(Field("owed", "That is", "choice", True, options=[(True, "Owed"), (False, "In credit")]))
        self.push(Form(f"Reconcile {a['name']}", fields, submit, width=76, submit="Reconcile",
                       info=[(f"Cleared balance here: {fmt(a['cleared_balance'])}", "modal_b"),
                             ("Enter the current balance from your bank's website or statement.", "modal_dim")]))

    # ── import / export ──────────────────────────────────────────────────
    def dlg_import(self):
        accts = self.account_choices()
        if not accts:
            self.notify("Add an account first", error=True)
            return
        files = importer.recent_files()
        if not files:
            self.dlg_import_form("~/Downloads/")
            return
        items = [(None, "In ~/Downloads, newest first", "")]
        items += [(path, os.path.basename(path), f"{when:%b %d %H:%M}") for path, when in files]
        items += [(None, "", ""), ("", "Type a path to another file…", "")]
        self.push(Picker("Import bank file", items, self.dlg_import_form, width=72,
                         info="Download a CSV / OFX from your bank's website, then pick it here."))

    def dlg_import_form(self, path):
        accts = self.account_choices()

        def submit(f, app):
            path = os.path.expanduser(f["path"].text.strip())
            if not os.path.isfile(path):
                return "File not found"
            rows = importer.read_file(path)
            aid = f["account"].value
            if not rows:
                return "No transactions in this file"
            app.pop(f)
            if importer.is_first_import(self.b, aid):
                self.dlg_import_start(aid, rows, f["invert"].value)
            else:
                self.dlg_import_plan(aid, rows, f["invert"].value)
            return None

        self.push(Form("Import bank file", [
            Field("path", "File", "path", path or "~/Downloads/", hint="CSV, OFX or QFX · Tab completes paths"),
            Field("account", "Into account", "choice", self.account_id or accts[0][0], options=accts),
            Field("invert", "Signs", "choice", None,
                  options=[(None, "Automatic"), (False, "As in file (negative = outflow)"),
                           (True, "Flip (charges are positive)")]),
        ], submit, width=72, submit="Preview",
            info=[("Download a CSV/OFX from your bank's website, then load it here.", "modal_dim")]))

    def dlg_import_start(self, aid, rows, invert):
        """First file into an account: choose the day it starts from, so older history isn't pulled in."""
        first, last = min(r.date for r in rows), max(r.date for r in rows)
        start = importer.default_start(self.b, aid, rows)
        sb = self.b.q1("SELECT date, amount FROM transactions WHERE account_id=? AND kind='starting'", (aid,))
        info = [(f"This file covers {first:%b %d, %Y} – {last:%b %d, %Y} ({len(rows)} transactions).", "modal"),
                ("Transactions before the start date are left out. Only asked on an account's first import.",
                 "modal_dim")]
        if sb:
            info.append((f"Starting balance: {fmt(sb['amount'])} on {dt.date.fromisoformat(sb['date']):%b %d, %Y}"
                         " (it already counts everything before it).", "modal_dim"))

        def submit(f, app):
            day = parse_date(f["start"].text)
            if day > last:
                return f"The file ends on {last:%b %d, %Y}"
            keep = importer.since(rows, day)
            app.pop(f)
            self.dlg_import_plan(aid, keep, invert, skipped=len(rows) - len(keep))
            return None

        self.push(Form("First import: where to start", [
            Field("start", "Start from", "date", start.isoformat(), hint="t, y, 10/3, 2026-10-03 …"),
        ], submit, width=72, submit="Continue", info=info))

    def dlg_import_plan(self, aid, rows, invert, skipped=0):
        choice = invert
        if invert is None:
            invert = importer.suggest_flip(self.b, aid, rows)
        importer.mark_duplicates(self.b, aid, rows, invert)
        plan = importer.plan_import(self.b, aid, rows, invert)
        if not plan:
            self.notify("Nothing new to import: every transaction is already here", error=True)
            return
        flipped = invert and choice is None
        entered, counted = sum(r.entered for r in rows), sum(r.counted for r in rows)
        dupes = len(rows) - len(plan) - entered - counted
        matched = [r for r in rows if r.entered]

        def picked(keep):
            chosen = [plan[i] for i in keep]
            if not chosen:
                self.notify("Nothing imported: every transaction was left out", error=True)
                return
            self.dlg_import_ask(chosen, lambda: self.dlg_import_preview(
                aid, chosen, dupes, flipped, entered, skipped, matched, left_out=len(plan) - len(chosen),
                counted=counted))

        items = [(f"{r.date:%b %d}  {r.payee or r.memo or '(no description)'}", fmt(amt)) for r, amt, _ in plan]
        info = f"{len(plan)} new" + (f" · {dupes + entered} duplicates already in this account were dropped"
                                     if dupes + entered else "") \
            + (f" · {counted} already in the starting balance were dropped" if counted else "") \
            + ". Untick any you don't want recorded."
        self.push(Checklist("Choose transactions to import", items, picked, info=info))

    def dlg_import_ask(self, plan, then):
        """One pop-up per transaction nothing matched: pick its category (also used for the same payee)."""
        queue = [i for i, (_, _, c) in enumerate(plan) if c is None]
        cats = self.category_options(include_cc=False)

        def step(pos):
            while pos < len(queue) and plan[queue[pos]][2] is not None:
                pos += 1  # already answered via an earlier transaction from the same payee
            if pos >= len(queue):
                then()
                return
            r, amt, _ = plan[queue[pos]]
            left = sum(1 for j in queue[pos:] if plan[j][2] is None)

            def pick(cid):
                if cid == "rest":
                    then()
                    return
                if cid != "skip":
                    key = importer.payee_key(r.payee)
                    for j in queue[pos:]:
                        o = plan[j][0]
                        if plan[j][2] is None and (o.payee.lower() == r.payee.lower()
                                                   or (key and importer.payee_key(o.payee) == key)):
                            plan[j] = (o, plan[j][1], cid)
                step(pos + 1)

            items = [("skip", "Skip: leave this one uncategorized", ""),
                     ("rest", "Skip the rest and go to the preview", f"{left} left"), (None, "", "")] + cats
            kind = "deposit" if amt > 0 else "spent"
            self.push(Picker(clip(f"{r.payee or r.memo or '(no description)'}", 50), items, pick, width=72,
                             placeholder="type a category…",
                             info=f"{fmt(abs(amt))} {kind} on {r.date:%b %d}  ·  {left} to sort  ·  Esc cancels"))

        step(0)

    def dlg_import_preview(self, aid, plan, dupes, flipped, entered=0, skipped=0, matched=(), left_out=0,
                           counted=0):
        inflow = sum(a for _, a, _ in plan if a > 0)
        outflow = -sum(a for _, a, _ in plan if a < 0)
        missing = sum(1 for _, _, c in plan if c is None)
        lines = [f"{len(plan)} new  ·  in {fmt(inflow)}  ·  out {fmt(outflow)}"]
        income = [a for _, a, c in plan if c == self.b.rta_id and a > 0]
        if income:
            lines.append(f"+{fmt(sum(income))} to Ready to Assign from {len(income)} deposit"
                         f"{'s' if len(income) > 1 else ''}: more money to assign")
        skips = [f"{dupes} imported before" if dupes else "", f"{entered} you already entered" if entered else "",
                 f"{skipped} before the start date" if skipped else "",
                 f"{counted} already in the starting balance" if counted else "",
                 f"{left_out} left out by you" if left_out else ""]
        if any(skips):
            lines.append("Skipped: " + " · ".join(x for x in skips if x))
        if matched:
            lines.append(clip("Already entered: " + ", ".join(
                f"{clip(r.payee or r.memo or '?', 16)} {fmt(abs(r.amount))} {r.date:%b %d}" for r in matched[:3])
                + (f" … +{len(matched) - 3}" if len(matched) > 3 else ""), 70))
        if flipped:
            lines.append("Charges are positive in this file, so signs were flipped.")
        lines.append("")
        for r, amt, cid in plan[:12]:
            cat = "Ready to Assign" if cid == self.b.rta_id else (self.b.category_name(cid) or "⚠ none")
            lines.append(f"{r.date}  {ljust(r.payee or r.memo, 24)} {rjust(fmt(amt), 11)}  {clip(cat, 16)}")
        if len(plan) > 12:
            lines.append(f"… and {len(plan) - 12} more")
        lines.append("")
        lines.append(f"{missing} without a category: they'll show ⚠ Needs a category." if missing
                     else "✓ Every transaction has a category.")

        def go():
            self.checkpoint("import")
            n = importer.save_plan(self.b, aid, plan)
            self.refresh()
            self.open_register(aid)
            self.notify(f"Imported {n} transactions · u to undo")

        self.push(Confirm("Import preview", lines, go, yes=f"Import {len(plan)}"))

    def dlg_export(self):
        default = f"~/finance-budget-export-{dt.date.today():%Y%m%d}.csv"

        def submit(f, app):
            n = importer.export_csv(self.b, f["path"].text.strip())
            self.notify(f"Exported {n} rows to {f['path'].text.strip()}")
            return None

        self.push(Form("Export transactions to CSV", [Field("path", "File", "path", default)], submit, width=70,
                       submit="Export"))

    # ── scheduled ────────────────────────────────────────────────────────
    def dlg_scheduled(self, s=None):
        acct_id = s["account_id"] if s else (self.account_id or self.default_account())
        if acct_id is None:
            self.notify("Add an account first", error=True)
            return
        amt = s["amount"] if s else 0
        payee = ""
        if s:
            payee = f"Transfer : {s['transfer_name']}" if s["transfer_account_id"] else s["payee"]
        tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
        form = None
        fields = [
            Field("account", "Account", "choice", acct_id, options=self.account_choices(extra_id=acct_id)),
            Field("date", "Next date", "date", s["next_date"] if s else tomorrow),
            Field("freq", "Repeats", "choice", s["frequency"] if s else "monthly", options=FREQUENCIES),
            Field("payee", "Payee", "combo", payee, allow_new=True,
                  options=lambda: self.payee_options(form["account"].value)),
            Field("category", "Category", "combo", self.b.category_name(s["category_id"]) if s and s["category_id"] else "",
                  options=self.category_options()),
            Field("memo", "Memo", value=s["memo"] if s else ""),
            Field("outflow", "Outflow", "money", to_input(-amt) if amt < 0 else ""),
            Field("inflow", "Inflow", "money", to_input(amt) if amt > 0 else ""),
        ]

        def on_change(f, key):
            if key == "payee":
                o = f["payee"].exact()
                if o and o[0][0] == "payee" and not f["category"].text:
                    cid = self.b.last_category_for(o[0][1])
                    if cid:
                        f["category"].input.set(self.b.category_name(cid))

        def submit(f, app):
            day = parse_date(f["date"].text)
            amount = parse_amount(f["inflow"].text) - parse_amount(f["outflow"].text)
            transfer, payee_name = None, f["payee"].text.strip()
            o = f["payee"].exact()
            if o and o[0][0] == "transfer":
                transfer, payee_name = o[0][1], ""
            cat = f["category"].value if f["category"].text.strip() else None
            if f["category"].text.strip() and cat is None:
                return "Pick a category from the list"
            self.checkpoint("schedule")
            self.b.save_scheduled(s["id"] if s else None, f["account"].value, day, f["freq"].value, payee_name,
                                  cat, f["memo"].text.strip(), amount, transfer)
            if day <= dt.date.today():
                n = self.b.process_scheduled()
                self.notify(f"Scheduled · entered {n} due now")
            self.refresh()
            return None

        form = Form("Edit scheduled" if s else "Schedule a transaction", fields, submit, on_change, width=70)
        self.push(form)

    # ── settings ─────────────────────────────────────────────────────────
    def dlg_settings(self):
        def submit(f, app):
            name = f["name"].text.strip() or "My Budget"
            sym = f["currency"].text
            self.b.set("name", name)
            self.b.set("currency", sym)
            money.CURRENCY = sym
            self.notify("Settings saved")
            return None

        self.push(Form("Budget settings", [
            Field("name", "Budget name", value=self.b.get("name", "My Budget")),
            Field("currency", "Currency symbol", value=money.CURRENCY, hint="e.g. $  €  £  ¥  kr  (blank for none)"),
        ], submit, width=60, info=[(f"Data file: {self.b.path}", "modal_dim")]))
