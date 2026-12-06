"""What the web page can do with a budget. Every number and change comes from model.Budget.

All calls run on one thread, because a Budget keeps one SQLite connection and its undo history.
Rules match the terminal app's dialogs (tui/dialogs.py), so both behave the same way.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import os
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from . import importer, money
from .model import ACCOUNT_TYPES, Budget, CREDIT_TYPES, FREQUENCIES, GOAL_TYPES, default_path
from .money import fmt, month_add, month_label, parse_amount, this_month

MAX_CENTS = 10 ** 12
GOAL_KINDS = {kind for kind, _ in GOAL_TYPES if kind}
WHOLE_BUDGET = {"under", "last", "spent", "average", "zero"}
MAX_IMPORT_BYTES = 20 * 1024 * 1024
ACCOUNT_KINDS = {key for key, _, _ in ACCOUNT_TYPES}
FREQUENCY_KEYS = {key for key, _ in FREQUENCIES}
DEFAULT_PLAN = [["Living expenses", 70], ["Savings & investing", 20], ["Debt / giving", 10]]
RANGES = (1, 3, 6, 12)


class BudgetError(ValueError):
    """Something you can fix. The message is meant for you."""


def _month(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
        raise BudgetError("Bad month")
    return value


def _money(value, label="amount") -> int:
    # The parser drops unknown characters, so "1e400" would quietly become 1400. Refuse those here.
    if not isinstance(value, str) or len(value) > 64 or not re.fullmatch(r"[0-9.,+\-*/() $]*", value):
        raise BudgetError(f"Enter an {label}, like 12.50")
    try:
        cents = parse_amount(value)
    except (ValueError, ArithmeticError):
        raise BudgetError(f"Enter an {label}, like 12.50 or 10+5") from None
    if abs(cents) > MAX_CENTS:
        raise BudgetError("That amount is too large")
    return cents


def _text(value, limit=200) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _date(value) -> str:
    try:
        return dt.date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise BudgetError("Pick a date") from None


def _int(value, label):
    if isinstance(value, bool) or not isinstance(value, int):
        raise BudgetError(f"Pick a {label}")
    return value


class BudgetApi:
    def __init__(self, path=None):
        self.path = path or default_path()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="budget")
        self.b = None

    def close(self):
        def shut():
            if self.b:
                self.b.close()
                self.b = None
        self.pool.submit(shut).result()
        self.pool.shutdown()

    def _run(self, fn, *args):
        return self.pool.submit(self._guarded, fn, *args).result()

    def _guarded(self, fn, *args):
        if self.b is None:
            self.b = Budget(self.path)
            try:
                self.b.daily_backup()
            except OSError:
                pass  # same as the terminal app: a failed backup shouldn't lock you out
        self.b.sync()
        money.CURRENCY = self.b.get("currency", "$")
        return fn(*args)

    # ── reading ──────────────────────────────────────────────────────────
    def state(self, month=None, show_hidden=False):
        return self._run(self._state, _month(month) if month else this_month(), bool(show_hidden))

    def _state(self, month, show_hidden=False):
        b = self.b
        if b.process_scheduled():  # the terminal app enters due transactions when it opens, too
            b.sync()
        mv = b.month_view(month, show_hidden)
        under = [r for r in mv.by_id.values() if r.goal and r.goal.underfunded]
        groups = [{"id": g.id, "name": g.name, "system": g.system, "assigned": g.assigned, "activity": g.activity,
                   "available": g.available, "cats": [self._row(c) for c in g.cats]}
                  for g in mv.groups if not g.hidden]
        return {
            "name": b.get("name", "My Budget"), "month": month, "label": month_label(month),
            "prev": month_add(month, -1), "next": month_add(month, 1), "current": this_month(),
            "today": dt.date.today().isoformat(), "rta": mv.rta, "uncategorized": mv.uncategorized,
            "overspent_prev": mv.overspent_prev, "age_of_money": b.age_of_money(),
            "summary": {"carry": mv.carry_total, "assigned": mv.assigned, "activity": mv.activity_total,
                        "available": mv.available_total, "future": mv.assigned_future},
            "underfunded": sum(r.goal.underfunded for r in under), "underfunded_count": len(under),
            "unplanned": self._unplanned(month),
            "targets": sum(r.goal.needed for r in mv.by_id.values() if r.goal),
            "undo": b.undo_stack[-1][0] if b.undo_stack else None,
            "redo": b.redo_stack[-1][0] if b.redo_stack else None,
            "groups": groups, "currency": money.CURRENCY, "show_hidden": show_hidden,
            "accounts": [self._account(a) for a in b.accounts(include_closed=False)],
            "closed_accounts": [self._account(a) for a in b.accounts() if a["closed"]],
            "payees": b.payees()[:300],
            "group_options": [{"id": g["id"], "name": g["name"]} for g in b.groups()],
            "goal_types": [{"id": k, "name": n} for k, n in GOAL_TYPES],
            "account_types": [{"id": k, "name": n, "owed": k in CREDIT_TYPES or k == "liability"}
                              for k, n, _ in ACCOUNT_TYPES],
        }

    def _account(self, a):
        return {"id": a["id"], "name": a["name"], "type": a["type"], "on_budget": bool(a["on_budget"]), "note": a["note"],
                "owed": a["type"] in CREDIT_TYPES or a["type"] == "liability", "closed": bool(a["closed"]),
                "balance": a["balance"], "cleared": a["cleared_balance"], "uncleared": a["uncleared_balance"],
                "reconciled": self.b.get(f"reconciled:{a['id']}")}

    def _unplanned(self, month):
        """Your mySystem rule: money that keeps going to a category with no plan gets a small savings goal.
        Looks at this month and the last two, and only suggests. Nothing changes until you click."""
        b = self.b
        dismissed = set(json.loads(b.get("unplanned_dismissed", "[]")))
        months = [month_add(month, -i) for i in range(3)]
        states = b.timeline(month)
        out = []
        for row in b.month_view(month).by_id.values():
            if row.goal or row.is_cc or row.id in dismissed:
                continue
            spent = [max(0, -states[m].cats[row.id].activity) if m in states and row.id in states[m].cats else 0 for m in months]
            total, active = sum(spent), sum(1 for x in spent if x)
            if total:
                monthly = total / active
                suggest = max(500, int(math.ceil(monthly / 500) * 500))  # rounded up to the next $5
                out.append({"id": row.id, "name": row.name, "spent": total, "months": active, "suggest": suggest})
        return sorted(out, key=lambda x: -x["spent"])[:8]

    def _do_dismiss_unplanned(self, d):
        c = self._cat(d.get("cat"))
        seen = set(json.loads(self.b.get("unplanned_dismissed", "[]")))
        seen.add(c["id"])
        self.b.set("unplanned_dismissed", json.dumps(sorted(seen)))
        return {"message": f"Won't suggest {c['name']} again"}

    def balances(self, names):
        """What's available right now in the named categories, for the move-out tracker."""
        return self._run(self._balances, names)

    def _balances(self, names):
        rows = self.b.month_view(this_month()).by_id.values()
        wanted = {n.lower() for n in names}
        return {r.name: r.m.available for r in rows if r.name.lower() in wanted}

    def _row(self, c):
        goal = None
        if c.goal:
            goal = {"kind": c.goal.kind, "target": c.goal.target, "needed": c.goal.needed,
                    "underfunded": c.goal.underfunded, "progress": c.goal.progress,
                    "text": c.goal.text.format(fmt(c.goal.target))}
        return {"id": c.id, "name": c.name, "note": c.note, "is_cc": c.is_cc, "hidden": c.hidden, "group_id": c.group_id, "carry": c.m.carry,
                "assigned": c.m.assigned, "activity": c.m.activity, "available": c.m.available,
                "cash_over": c.m.cash_over, "credit_over": c.m.credit_over, "goal": goal}

    def category(self, month, cid):
        return self._run(self._category, _month(month), cid)

    def _category(self, month, cid):
        c = self._cat_row(month, cid)
        cat = self.b.category(cid)
        return {**self._row(c), "goal_type": cat["goal_type"], "goal_amount": cat["goal_amount"],
                "goal_date": cat["goal_date"], "goal_payee": cat["goal_payee"],
                "options": [{"mode": mode, "label": label, "value": value}
                            for mode, label, value in self._options(month, c)]}

    def _options(self, month, c):
        b = self.b
        options = []
        if c.goal:
            options.append(("under", "Underfunded", c.m.assigned + c.goal.underfunded))
        return options + [("last", "Assigned last month", b.assigned_last(month, c.id)),
                          ("spent", "Spent last month", b.spent_last(month, c.id)),
                          ("avg_assigned", "Average assigned", b.avg_assigned(month, c.id)),
                          ("average", "Average spent", b.avg_spent(month, c.id)),
                          ("zero_available", "Reset available to zero", c.m.assigned - c.m.available),
                          ("zero", "Reset assigned to zero", 0)]

    def register(self, account=None):
        return self._run(self._register, account)

    def _register(self, account):
        b = self.b
        if account is not None and not b.account(account):
            raise BudgetError("No such account")
        splits = b.splits()
        rows = list(reversed(b.transactions(account)))[:2000]
        def plain(t):
            parts = splits.get(t["id"], [])
            pair = b.txn(t["transfer_txn_id"]) if t["transfer_txn_id"] else None
            category = t["category_id"] if t["category_id"] is not None else (pair["category_id"] if pair else None)
            return {"id": t["id"], "account": t["account_id"], "account_name": t["account_name"], "date": t["date"],
                    "payee": f"Transfer: {t['transfer_name'] or 'deleted account'}" if t["transfer_account_id"] else t["payee"], "plain_payee": t["payee"],
                    "transfer_account": t["transfer_account_id"], "category": category,
                    "category_name": "Split" if parts else (b.category_name(category) if category else ""),
                    "memo": t["memo"], "amount": t["amount"], "cleared": t["cleared"], "kind": t["kind"], "on_budget": bool(t["on_budget"]),
                    "splits": [{"category": s["category_id"], "category_name": s["category_name"] or "", "amount": s["amount"], "memo": s["memo"]} for s in parts]}
        return {"rows": [plain(t) for t in rows], "categories": self._category_options(), "payees": b.payees()[:500]}

    def _category_options(self):
        b = self.b
        return [{"id": b.rta_id, "name": "Ready to Assign", "group": "Inflow"}] + [
            {"id": c["id"], "name": c["name"], "group": c["group_name"]} for c in b.categories() if not c["hidden"] and c["system"] != "cc"]

    def scheduled(self):
        return self._run(self._scheduled)

    def _scheduled(self):
        rows = [{"id": r["id"], "account": r["account_id"], "account_name": r["account_name"], "next_date": r["next_date"], "frequency": r["frequency"],
                 "payee": r["payee"], "category": r["category_id"], "category_name": r["category_name"] or "", "memo": r["memo"], "amount": r["amount"],
                 "transfer_account": r["transfer_account_id"], "transfer_name": r["transfer_name"]} for r in self.b.scheduled()]
        return {"rows": rows, "frequencies": [{"id": k, "name": n} for k, n in FREQUENCIES], "categories": self._category_options(), "payees": self.b.payees()[:500]}

    def reports(self, month=None, span=3):
        return self._run(self._reports, _month(month) if month else this_month(), span)

    def _reports(self, month, span):
        b = self.b
        try:
            span = int(span)
        except (TypeError, ValueError):
            raise BudgetError("Bad range") from None
        if span not in RANGES:
            raise BudgetError("Bad range")
        first = month_add(month, -(span - 1))
        names = {c["id"]: (c["name"], c["group_name"]) for c in b.categories()}
        groups = defaultdict(list)
        for cid, spent in b.spending(first, month).items():
            name, group = names.get(cid, ("(deleted)", "Other"))
            groups[group].append({"name": name, "amount": spent})
        spending = sorted(({"group": g, "amount": sum(i["amount"] for i in items), "items": sorted(items, key=lambda i: -i["amount"])} for g, items in groups.items()), key=lambda g: -g["amount"])
        income = [{"month": m, "label": month_label(m, False), "income": i, "expense": e, "net": i - e} for m, i, e in b.income_expense(first, month)]
        worth = [{"month": m, "label": month_label(m, False), "assets": a, "debts": d, "net": a + d} for m, a, d in b.net_worth(month_add(month, -(max(span, 6) - 1)), month)]
        return {"month": month, "span": span, "first": first, "label": month_label(month, False), "first_label": month_label(first, False), "spending": spending, "income": income, "net_worth": worth}

    def plan(self, month=None):
        return self._run(self._plan, _month(month) if month else this_month())

    def _plan_load(self):
        try:
            saved = json.loads(self.b.get("plan_70_20_10", "") or "{}")
        except ValueError:
            saved = {}
        return saved.get("buckets") or [list(x) for x in DEFAULT_PLAN], saved.get("income")

    def _plan(self, month):
        buckets, fixed = self._plan_load()
        rows = self.b.income_expense(month, month)
        income = fixed if fixed is not None else (rows[-1][1] if rows else 0)
        return {"month": month, "label": month_label(month), "prev": month_add(month, -1), "next": month_add(month, 1), "fixed": fixed, "income": income,
                "total": sum(p for _, p in buckets), "buckets": [{"name": n, "percent": p, "amount": income * p // 100} for n, p in buckets]}

    def export_csv(self):
        return self._run(self._export)

    def _export(self):
        descriptor, path = tempfile.mkstemp(suffix=".csv")
        os.close(descriptor)
        try:
            importer.export_csv(self.b, path)
            with open(path, "rb") as f:
                return f.read()
        finally:
            os.unlink(path)

    # ── changing ─────────────────────────────────────────────────────────
    def do(self, action, data):
        handler = getattr(self, f"_do_{action}", None) if isinstance(action, str) and action.isidentifier() else None
        if not handler:
            raise BudgetError("Unknown action")
        return self._run(handler, data)

    def _cat(self, cid):
        _int(cid, "category")
        c = self.b.category(cid)
        if not c or c["system"] == "rta":
            raise BudgetError("No such category")
        return c

    def _cat_row(self, month, cid):
        self._cat(cid)
        row = self.b.month_view(month, show_hidden=True).by_id.get(cid)
        if not row:
            raise BudgetError("No such category")
        return row

    def _do_assign(self, d):
        month, c = _month(d.get("month")), self._cat(d.get("cat"))
        text = d.get("amount", "")
        amount = _money(text)  # checked first, so a typo doesn't leave an empty undo step
        if isinstance(text, str) and text.strip()[:1] in ("+", "-"):  # +50 or -20 adjusts what's there, like the terminal
            amount += self.b.assigned(month, c["id"])
        self.b.checkpoint(f"assign to {c['name']}")
        self.b.set_assigned(month, c["id"], amount)
        return {"message": ""}

    def _do_move(self, d):
        month, src, dst = _month(d.get("month")), d.get("from"), d.get("to")
        amount = _money(d.get("amount", ""))
        if amount <= 0:
            raise BudgetError("Enter how much to move")
        if src == dst:
            raise BudgetError("Pick two different places")
        for cid in (src, dst):
            if cid is not None:
                self._cat(cid)
        self.b.checkpoint("move money")
        self.b.move_money(month, src, dst, amount)
        return {"message": f"Moved {fmt(amount)}"}

    def _do_auto_all(self, d):
        month, mode = _month(d.get("month")), d.get("mode")
        if mode not in WHOLE_BUDGET:
            raise BudgetError("Pick an option")
        b = self.b
        rows = list(b.month_view(month).by_id.values())
        b.checkpoint("auto-assign")
        if mode == "under":
            for r in rows:
                if r.goal and r.goal.underfunded:
                    b.set_assigned(month, r.id, r.m.assigned + r.goal.underfunded, commit=False)
        else:
            value = {"last": lambda r: b.assigned_last(month, r.id), "spent": lambda r: b.spent_last(month, r.id),
                     "average": lambda r: b.avg_spent(month, r.id), "zero": lambda r: 0}[mode]
            for r in rows:
                b.set_assigned(month, r.id, value(r), commit=False)
        b.changed()
        return {"message": "Assigned"}

    def _do_auto_one(self, d):
        month = _month(d.get("month"))
        c = self._cat_row(month, d.get("cat"))
        match = [value for mode, _, value in self._options(month, c) if mode == d.get("mode")]
        if not match:
            raise BudgetError("Pick an option")
        self.b.checkpoint(f"auto-assign {c.name}")
        self.b.set_assigned(month, c.id, match[0])
        return {"message": f"Assigned {fmt(match[0])} to {c.name}"}

    def _do_target(self, d):
        c = self._cat(d.get("cat"))
        kind = d.get("kind") or None
        if kind is not None and kind not in GOAL_KINDS:
            raise BudgetError("Pick a target type")
        amount = date = payee = None
        if kind == "income_pct":
            amount, payee = _money(d.get("percent", ""), "percent"), _text(d.get("payee"))
            if not 0 < amount <= 10000:
                raise BudgetError("Enter a percent between 0 and 100")
            if not payee:
                raise BudgetError("Enter the payee to match")
        elif kind:
            amount = _money(d.get("amount", ""))
            if amount <= 0:
                raise BudgetError("Enter a target amount")
            if kind == "by_date":
                date = _date(d.get("date"))
        self.b.checkpoint("set target")
        self.b.set_goal(c["id"], kind, amount, date, payee)
        return {"message": "Target removed" if not kind else f"Target set for {c['name']}"}

    def _do_add_group(self, d):
        name = _text(d.get("name"), 80)
        if not name:
            raise BudgetError("Give it a name")
        self.b.checkpoint("new group")
        return {"id": self.b.add_group(name), "message": f"Added {name}"}

    def _do_add_category(self, d):
        name, gid = _text(d.get("name"), 80), d.get("group")
        if not name:
            raise BudgetError("Give it a name")
        if gid not in {g["id"] for g in self.b.groups()}:
            raise BudgetError("Pick a group")
        self.b.checkpoint("new category")
        return {"id": self.b.add_category(gid, name), "message": f"Added {name}"}

    def _txn_amount(self, d):
        out, into = _money(d.get("outflow") or "0"), _money(d.get("inflow") or "0")
        if out < 0 or into < 0:
            raise BudgetError("Enter a positive amount")
        if out and into:
            raise BudgetError("Fill in outflow or inflow, not both")
        return into - out

    def _do_save_txn(self, d):
        b, tid = self.b, d.get("id")
        old = None
        if tid is not None:
            _int(tid, "transaction")
            old = b.txn(tid)
            if not old:
                raise BudgetError("That transaction no longer exists")
        account = _int(d.get("account"), "account")
        acct = b.account(account)
        if not acct:
            raise BudgetError("Pick an account")
        amount = self._txn_amount(d)
        transfer = d.get("transfer_account")
        if transfer is not None:
            _int(transfer, "transfer account")
            if not b.account(transfer):
                raise BudgetError("Pick the account to transfer to")
            if transfer == account:
                raise BudgetError("Can't transfer an account to itself")
        payee, cat = "" if transfer else _text(d.get("payee")), d.get("category")
        lines = None
        if d.get("splits"):
            if transfer:
                raise BudgetError("Transfers can't be split")
            lines = self._split_lines(d["splits"])
            if sum(l[1] for l in lines) != amount:
                raise BudgetError(f"Split lines total {fmt(sum(l[1] for l in lines))} but the amount is {fmt(amount)}")
            cat = None
        elif not amount and not old:
            raise BudgetError("Enter an amount")
        if not lines:
            if cat is not None:
                _int(cat, "category")
                if not b.category(cat):
                    raise BudgetError("Pick a category")
            elif payee and not old and not transfer:
                cat = b.last_category_for(payee)
            if cat is None and amount > 0 and acct["on_budget"] and not transfer:
                cat = b.rta_id
        if not acct["on_budget"] and not transfer:
            cat = None
        cleared = d.get("cleared") or (old["cleared"] if old else "u")
        if cleared not in ("u", "c", "r"):
            raise BudgetError("Bad status")
        date = _date(d.get("date"))
        b.checkpoint("edit transaction" if old else "add transaction")
        saved = b.save_transaction(tid, account, date, payee, cat, _text(d.get("memo"), 500), amount, cleared=cleared, transfer_account_id=transfer, splits=lines)
        taken = ", ".join(f"{fmt(n)} to {name}" for name, n in b.last_taken)
        return {"id": saved, "message": f"Saved. Set aside {taken}" if taken else "Saved"}

    def _split_lines(self, raw):
        if not isinstance(raw, list) or len(raw) > 100:
            raise BudgetError("Bad split")
        lines = []
        for item in raw:
            if not isinstance(item, dict):
                raise BudgetError("Bad split")
            amount = self._txn_amount(item)
            if not amount:
                raise BudgetError("Each split line needs an amount")
            cat = item.get("category")
            if cat is not None:
                _int(cat, "category")
                if not self.b.category(cat):
                    raise BudgetError("Pick a category for each split line")
            lines.append((cat, amount, _text(item.get("memo"), 500)))
        if len(lines) < 2:
            raise BudgetError("A split needs at least two lines")
        return lines

    def _do_delete_txn(self, d):
        b, tid = self.b, _int(d.get("id"), "transaction")
        if not b.txn(tid):
            raise BudgetError("That transaction no longer exists")
        b.checkpoint("delete transaction")
        b.delete_transaction(tid)
        return {"message": "Deleted"}

    # ── accounts ─────────────────────────────────────────────────────────
    def _acct(self, d):
        aid = _int(d.get("id"), "account")
        a = self.b.account(aid)
        if not a:
            raise BudgetError("That account no longer exists")
        return a

    def _do_edit_account(self, d):
        b, a = self.b, self._acct(d)
        name = _text(d.get("name"), 80)
        if not name:
            raise BudgetError("Name can't be empty")
        other = b.account_by_name(name)
        if other and other["id"] != a["id"]:
            raise BudgetError("Another account already has that name")
        b.checkpoint("edit account")
        b.update_account(a["id"], name, _text(d.get("note"), 500))
        return {"message": "Saved"}

    def _do_close_account(self, d):
        a = self._acct(d)
        self.b.checkpoint("reopen account" if a["closed"] else "close account")
        self.b.set_account_closed(a["id"], not a["closed"])
        return {"message": f"Reopened {a['name']}" if a["closed"] else f"Closed {a['name']}"}

    def _do_delete_account(self, d):
        a = self._acct(d)
        self.b.checkpoint("delete account")
        self.b.delete_account(a["id"])
        return {"message": f"Deleted {a['name']}"}

    def _do_reconcile(self, d):
        b, a = self.b, self._acct(d)
        actual = _money(d.get("balance", ""), "balance")
        if a["type"] in CREDIT_TYPES or a["type"] == "liability":
            actual = -abs(actual) if d.get("owed", True) else actual
        b.checkpoint("reconcile")
        diff = b.reconcile(a["id"], actual)
        return {"message": f"Reconciled with a {fmt(diff)} adjustment" if diff else "Reconciled", "difference": diff}

    # ── categories and groups ────────────────────────────────────────────
    def _plain_cat(self, cid):
        c = self._cat(cid)
        if c["system"] == "cc":
            raise BudgetError("Credit card categories are managed from their account")
        return c

    def _group(self, gid):
        _int(gid, "group")
        g = next((x for x in self.b.groups(include_system=True) if x["id"] == gid), None)
        if not g:
            raise BudgetError("That group no longer exists")
        if g["system"]:
            raise BudgetError("This group is managed automatically")
        return g

    def _do_rename_category(self, d):
        c, name = self._plain_cat(d.get("cat")), _text(d.get("name"), 80)
        if not name:
            raise BudgetError("Name can't be empty")
        self.b.checkpoint("rename")
        self.b.rename_category(c["id"], name)
        return {"message": "Renamed"}

    def _do_category_note(self, d):
        c = self._cat(d.get("cat"))
        self.b.checkpoint("note")
        self.b.set_category_note(c["id"], _text(d.get("note"), 1000))
        return {"message": "Saved"}

    def _do_hide_category(self, d):
        c = self._plain_cat(d.get("cat"))
        hide = not c["hidden"]
        self.b.checkpoint("hide category" if hide else "show category")
        self.b.set_category_hidden(c["id"], hide)
        return {"message": f"Hid {c['name']}" if hide else f"Showing {c['name']} again"}

    def _do_move_category(self, d):
        c = self._plain_cat(d.get("cat"))
        if d.get("group") is not None:
            g = self._group(d["group"])
            self.b.checkpoint("move category")
            self.b.set_category_group(c["id"], g["id"])
            return {"message": f"Moved to {g['name']}"}
        if d.get("step") not in (1, -1):
            raise BudgetError("Bad move")
        self.b.checkpoint("move category")
        self.b.move_category(c["id"], d["step"])
        return {"message": ""}

    def _do_delete_category(self, d):
        b, c = self.b, self._plain_cat(d.get("cat"))
        replacement = d.get("replacement")
        if b.category_usage(c["id"]):
            self._plain_cat(replacement) if replacement is not None else None
            if replacement is None:
                raise BudgetError("It has history. Pick a category to move it to")
            if replacement == c["id"]:
                raise BudgetError("Pick a different category")
        else:
            replacement = None
        b.checkpoint("delete category")
        b.delete_category(c["id"], replacement)
        return {"message": f"Deleted {c['name']}" + (f". Its history moved to {b.category_name(replacement)}" if replacement else "")}

    def _do_rename_group(self, d):
        g, name = self._group(d.get("group")), _text(d.get("name"), 80)
        if not name:
            raise BudgetError("Name can't be empty")
        self.b.checkpoint("rename")
        self.b.rename_group(g["id"], name)
        return {"message": "Renamed"}

    def _do_move_group(self, d):
        g = self._group(d.get("group"))
        if d.get("step") not in (1, -1):
            raise BudgetError("Bad move")
        self.b.checkpoint("move group")
        self.b.move_group(g["id"], d["step"])
        return {"message": ""}

    def _do_delete_group(self, d):
        g = self._group(d.get("group"))
        if self.b.q1("SELECT COUNT(*) AS n FROM categories WHERE group_id=?", (g["id"],))["n"]:
            raise BudgetError("Move or delete the group's categories first")
        self.b.checkpoint("delete group")
        self.b.delete_group(g["id"])
        return {"message": f"Deleted {g['name']}"}

    # ── scheduled ────────────────────────────────────────────────────────
    def _do_save_scheduled(self, d):
        b, sid = self.b, d.get("id")
        if sid is not None and not b.q1("SELECT 1 AS x FROM scheduled WHERE id=?", (_int(sid, "schedule"),)):
            raise BudgetError("That schedule no longer exists")
        account = _int(d.get("account"), "account")
        if not b.account(account):
            raise BudgetError("Pick an account")
        day = _date(d.get("next_date"))
        if d.get("frequency") not in FREQUENCY_KEYS:
            raise BudgetError("Pick how often it repeats")
        amount, transfer, cat = self._txn_amount(d), d.get("transfer_account"), d.get("category")
        if not amount:
            raise BudgetError("Enter an amount")
        if transfer is not None and (_int(transfer, "transfer account") == account or not b.account(transfer)):
            raise BudgetError("Pick a different account to transfer to")
        if cat is not None and not b.category(_int(cat, "category")):
            raise BudgetError("Pick a category")
        payee = "" if transfer else _text(d.get("payee"))
        b.checkpoint("schedule")
        b.save_scheduled(sid, account, day, d["frequency"], payee, cat, _text(d.get("memo"), 500), amount, transfer)
        entered = b.process_scheduled() if day <= dt.date.today().isoformat() else 0
        return {"message": f"Scheduled. Entered {entered} due now" if entered else "Scheduled"}

    def _do_delete_scheduled(self, d):
        sid = _int(d.get("id"), "schedule")
        if not self.b.q1("SELECT 1 AS x FROM scheduled WHERE id=?", (sid,)):
            raise BudgetError("That schedule no longer exists")
        self.b.checkpoint("delete schedule")
        self.b.delete_scheduled(sid)
        return {"message": "Deleted"}

    def _do_enter_scheduled(self, d):
        sid = _int(d.get("id"), "schedule")
        row = self.b.q1("SELECT next_date FROM scheduled WHERE id=?", (sid,))
        if not row:
            raise BudgetError("That schedule no longer exists")
        self.b.checkpoint("enter scheduled")
        self.b.enter_scheduled(sid)
        return {"message": f"Entered for {row['next_date']}"}

    # ── plan and settings ────────────────────────────────────────────────
    def _do_save_plan(self, d):
        """The 70/20/10 plan is visual only. It never changes the budget."""
        buckets = d.get("buckets")
        if not isinstance(buckets, list) or not buckets or len(buckets) > 12:
            raise BudgetError("Bad plan")
        clean = []
        for item in buckets:
            if not isinstance(item, dict) or isinstance(item.get("percent"), bool) or not isinstance(item.get("percent"), int) or not 0 <= item["percent"] <= 100:
                raise BudgetError("Percentage must be between 0 and 100")
            clean.append([_text(item.get("name"), 60) or "Bucket", item["percent"]])
        income = d.get("income")
        fixed = None if income in (None, "") else _money(income)
        self.b.set("plan_70_20_10", json.dumps({"buckets": clean, "income": fixed}))
        return {"message": ""}

    def _do_settings(self, d):
        name = _text(d.get("name"), 80) or "My Budget"
        symbol = d.get("currency")
        if not isinstance(symbol, str) or len(symbol) > 5:
            raise BudgetError("Use a short currency symbol")
        self.b.set("name", name)
        self.b.set("currency", symbol)
        money.CURRENCY = symbol
        return {"message": "Settings saved"}

    def _do_set_cleared(self, d):
        b, tid = self.b, _int(d.get("id"), "transaction")
        if not b.txn(tid):
            raise BudgetError("That transaction no longer exists")
        if d.get("state") not in ("u", "c", "r"):
            raise BudgetError("Bad state")
        b.checkpoint("clear transaction")
        b.set_cleared(tid, d["state"])
        return {"message": ""}

    def _do_add_account(self, d):
        b, name, kind = self.b, _text(d.get("name"), 80), d.get("type")
        if not name:
            raise BudgetError("Give the account a name")
        if b.account_by_name(name):
            raise BudgetError("You already have an account with that name")
        if kind not in ACCOUNT_KINDS:
            raise BudgetError("Pick an account type")
        balance = _money(d.get("balance") or "0", "balance")
        if kind in CREDIT_TYPES or kind == "liability":
            balance = -abs(balance)
        day = dt.date.fromisoformat(_date(d.get("date")))
        b.checkpoint("add account")
        aid = b.add_account(name, kind, balance, day)
        note = " Its starting balance is now in Ready to Assign." if balance > 0 and b.account(aid)["on_budget"] and kind not in CREDIT_TYPES else ""
        return {"id": aid, "message": f"Added {name}.{note}"}

    # ── importing a bank file ────────────────────────────────────────────
    def import_preview(self, path, data):
        return self._run(self._import_preview, path, data)

    def import_commit(self, path, data):
        return self._run(self._import_commit, path, data)

    def _import_plan(self, path, d):
        """Worked out from the file each time, so what's saved can't differ from the rules used for the preview."""
        b, account = self.b, _int(d.get("account"), "account")
        acct = b.account(account)
        if not acct:
            raise BudgetError("Pick an account")
        if os.path.getsize(path) > MAX_IMPORT_BYTES:
            raise BudgetError("That file is too big to be a bank statement")
        try:
            rows = importer.read_file(path)
        except Exception as error:  # the parsers meet whatever a bank or a wrong file contains
            detail = str(error).rstrip(".") if isinstance(error, ValueError) else "it isn't in a format I can read"
            raise BudgetError(f"Couldn't read that file: {detail}. Use a CSV, OFX or QFX from your bank") from None
        if not rows:
            raise BudgetError("No transactions in that file")
        first, last = min(r.date for r in rows), max(r.date for r in rows)
        total = len(rows)
        is_first = importer.is_first_import(b, account)
        start = None
        if is_first:
            start = dt.date.fromisoformat(_date(d["start"])) if d.get("start") else importer.default_start(b, account, rows)
            if start > last:
                raise BudgetError(f"This file ends on {last.isoformat()}, so start on or before that day")
            rows = importer.since(rows, start)
        choice = d.get("invert")
        if choice not in (None, True, False):
            raise BudgetError("Bad option")
        invert = importer.suggest_flip(b, account, rows) if choice is None else choice
        importer.mark_duplicates(b, account, rows, invert)
        plan = importer.plan_import(b, account, rows, invert)
        if not acct["on_budget"]:  # tracking accounts don't use categories
            plan = [(r, amount, None) for r, amount, _ in plan]
        return {"acct": acct, "plan": plan, "rows": rows, "total": total, "first": first, "last": last,
                "is_first": is_first, "start": start, "invert": invert}

    def _import_preview(self, path, d):
        b, p = self.b, self._import_plan(path, d)
        rows, plan = p["rows"], p["plan"]
        entered = sum(r.entered for r in rows)
        counted = sum(r.counted for r in rows)
        starting = b.q1("SELECT date, amount FROM transactions WHERE account_id=? AND kind='starting'", (p["acct"]["id"],))
        options = [{"id": b.rta_id, "name": "Ready to Assign", "group": "Inflow"}] + [
            {"id": c["id"], "name": c["name"], "group": c["group_name"]}
            for c in b.categories() if not c["hidden"] and c["system"] != "cc"]
        return {
            "account": p["acct"]["id"], "account_name": p["acct"]["name"], "on_budget": bool(p["acct"]["on_budget"]),
            "credit": p["acct"]["type"] in CREDIT_TYPES,
            "first": p["first"].isoformat(), "last": p["last"].isoformat(), "total": p["total"],
            "is_first": p["is_first"], "start": p["start"].isoformat() if p["start"] else None,
            "before_start": p["total"] - len(rows), "invert": p["invert"],
            "starting": {"date": starting["date"], "amount": starting["amount"]} if starting else None,
            "imported_before": len(rows) - len(plan) - entered - counted, "entered": entered, "counted": counted,
            "categories": options,
            "rows": [{"id": r.import_id, "date": r.date.isoformat(), "payee": r.payee, "memo": r.memo, "amount": amount,
                      "category": cat, "key": importer.payee_key(r.payee), "pending": r.pending} for r, amount, cat in plan],
        }

    def _import_commit(self, path, d):
        b, p = self.b, self._import_plan(path, d)
        keep, chosen = d.get("keep"), d.get("categories")
        if not isinstance(keep, list) or not isinstance(chosen, dict):
            raise BudgetError("Bad request")
        wanted, plan = set(keep), []
        for r, amount, cat in p["plan"]:
            if r.import_id not in wanted:
                continue
            if p["acct"]["on_budget"] and r.import_id in chosen:
                cat = chosen[r.import_id]
                if cat is not None:
                    _int(cat, "category")
                    if not b.category(cat):
                        raise BudgetError("Pick a category")
            plan.append((r, amount, cat))
        if not plan:
            raise BudgetError("Nothing to import: none of those transactions are new")
        b.checkpoint("import")
        count = importer.save_plan(b, p["acct"]["id"], plan)
        return {"count": count, "message": f"Imported {count} transaction{'' if count == 1 else 's'}"}

    def _do_undo(self, d):
        label = self.b.undo()
        if not label:
            raise BudgetError("Nothing to undo. Changes from another window can't be undone here")
        return {"message": f"Undid {label}"}

    def _do_redo(self, d):
        label = self.b.redo()
        if not label:
            raise BudgetError("Nothing to redo")
        return {"message": f"Redid {label}"}
