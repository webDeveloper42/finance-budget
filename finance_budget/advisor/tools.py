"""What Penny can see: a compact budget snapshot plus read-only tools the model can call.

Every tool returns (data, summary): `data` goes back to the model as JSON, `summary` is the
one-line result shown under the tool call in the chat. Nothing here changes the budget; the
only thing Penny writes is its own database of goals and chats (see GoalStore).
"""
from __future__ import annotations

import ast
import inspect
import datetime as dt
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess

from .. import money
from ..model import CREDIT_TYPES, Budget, default_path
from ..money import month_add, month_label, month_range, this_month
from . import systems


def dollars(cents: int) -> str:
    return money.fmt(cents)


def _month(text: str | None, default: str | None = None) -> str:
    """Accepts 2026-10, 2026-10-05, 'this month', 'last month'; falls back to `default`."""
    t = (text or "").strip().lower()
    if not t:
        return default or this_month()
    if t in ("this month", "current", "now"):
        return this_month()
    if t in ("last month", "previous month"):
        return month_add(this_month(), -1)
    m = re.match(r"^(\d{4})-(\d{1,2})", t)
    if not m:
        raise ValueError(f"month must look like YYYY-MM, got '{text}'")
    return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}"


def _date(text: str | None) -> str | None:
    t = (text or "").strip()
    if not t:
        return None
    if re.match(r"^\d{4}-\d{2}$", t):
        return t + "-01"
    return money.parse_date(t).isoformat()


MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
          "october", "november", "december"]


def date_hints(text: str, today: dt.date | None = None) -> str:
    """Spell out the months behind words like 'last month' or 'in September'.

    Small models are bad at calendar math, so we do it for them and add a note to the message."""
    today = today or dt.date.today()
    cur = money.month_of(today)
    t = text.lower()
    hints = []
    if "last month" in t or "previous month" in t:
        hints.append(f"last month = {month_add(cur, -1)}")
    if "this month" in t:
        hints.append(f"this month = {cur}")
    if "next month" in t:
        hints.append(f"next month = {month_add(cur, 1)}")
    m = re.search(r"(?:last|past|previous)\s+(\d{1,2}|two|three|four|five|six|twelve)\s+months", t)
    if m:
        words = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "twelve": 12}
        n = int(words.get(m.group(1), m.group(1)))
        hints.append(f"last {n} months = {month_add(cur, -n)} to {month_add(cur, -1)}")
    if "this year" in t:
        hints.append(f"this year = {today.year}-01 to {cur}")
    if "last year" in t:
        hints.append(f"last year = {today.year - 1}-01 to {today.year - 1}-12")
    for i, name in enumerate(MONTHS, 1):
        mm = re.search(rf"\b{name[:3]}(?:{name[3:]})?\b\.?(?:\s+(\d{{4}}))?", t)
        if not mm or name == "may" and not re.search(r"\b(in|of|for|since|until|by|during)\s+may\b", t):
            continue
        year = int(mm.group(1)) if mm.group(1) else None
        if year is None:   # a bare month name means the most recent one, or the next one for deadlines
            if re.search(rf"\b(by|until|before|next)\s+{name[:3]}", t):
                year = today.year if i >= today.month else today.year + 1
            else:
                year = today.year if i <= today.month else today.year - 1
        hints.append(f"{name.title()} = {year:04d}-{i:02d}")
    if not hints:
        return text
    return f"{text}\n\n(Dates: {'; '.join(hints)}. Today is {today.isoformat()}.)"


# question words -> the snapshot lines that answer them
HEALTH = ("how am i doing", "how are we doing", "how's my", "how is my", "overview", "review", "check-up",
          "checkup", "health", "doing ok", "on track", "summary", "summarize")
FACTS = [
    (HEALTH, "Ready to Assign"), (HEALTH, "OVERSPENT"), (HEALTH, "Underfunded"), (HEALTH, "TYPICAL MONTH"),
    (HEALTH, "EMERGENCY FUND"), (HEALTH, "Uncategorized"),
    (("emergency", "rainy day", "safety net", "cushion"), "EMERGENCY FUND"),
    (("assign", "unassigned", "job for"), "Ready to Assign"),
    (("net worth", "worth"), "Net worth"),
    (("afford", "left over", "leftover", "surplus", "income", "earn", "save each month", "per month"),
     "TYPICAL MONTH"),
    (("last month",), "LAST MONTH"),
    (("bill", "upcoming", "due", "scheduled"), "UPCOMING"),
    (("overspen", "over budget", "in the red"), "OVERSPENT"),
    (("age of money",), "Age of Money"),
    (("cut", "spend less", "save more", "reduce", "trim", "wasting", "too much"), "FLEXIBLE SPENDING"),
    (("goal",), "THE PERSON'S SAVED GOALS"),
    (("todo", "to-do", "my targets", "my plan", "q4", "fund next"), "TODO TARGETS"),
]


def fact_hints(text: str, snap: str) -> list[str]:
    """Snapshot lines relevant to the question, repeated next to it. A 3B model follows facts
    that sit beside the question far better than ones a page up in the system prompt."""
    t = text.lower()
    lines = snap.splitlines()
    out = []
    for words, prefix in FACTS:
        if any(w in t for w in words):
            out += [ln.strip() for ln in lines if ln.lstrip().startswith(prefix) and ln.strip() not in out]
    return out


# facts that fully answer a question on their own: no tool needed
LOOKUPS = ("Ready to Assign", "Net worth", "Age of Money", "EMERGENCY FUND", "TODO TARGETS")


def with_hints(text: str, snap: str, today: dt.date | None = None) -> tuple[str, bool]:
    """The message as sent to the model, and whether the attached facts already answer it."""
    facts = fact_hints(text, snap)
    dated = date_hints(text, today)
    if facts:
        dated += "\n\n(Relevant facts, already calculated: " + " | ".join(facts) + ")"
    planning = re.search(r"\b(how long|per month|by (?:next|the end|\w+ 20\d\d)|afford|pay off|if i)\b", text.lower())
    direct = bool(facts) and dated.count("(Dates:") == 0 and not planning and all(
        f.startswith(LOOKUPS) for f in facts)
    if direct:
        # Leaving the tools out would be surer, but for qwen they sit in the system prompt and
        # dropping them throws away Ollama's prompt cache (~40 s to re-read on a CPU).
        dated += "\n(These facts answer the question: reply directly, no tool call needed.)"
    return dated, direct


# ── goals memory ─────────────────────────────────────────────────────────

class GoalStore:
    """Penny's own SQLite memory, kept next to the budget file: the person's goals and the chat log.

    `legacy_json` is an old penny-goals-*.json file; its goals are imported once, then it's renamed
    to *.migrated."""

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS goals (
        id INTEGER PRIMARY KEY,
        goal TEXT NOT NULL,
        target REAL,
        by_date TEXT,
        added TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS chat (
        id INTEGER PRIMARY KEY,
        ts TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
        role TEXT NOT NULL,
        content TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """

    def __init__(self, path: str, legacy_json: str | None = None):
        self.path = path
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(self.SCHEMA)
        if legacy_json and os.path.exists(legacy_json):
            self._import(legacy_json)
        self.items: list[dict] = []
        self.load()

    def _import(self, legacy_json: str):
        try:
            with open(legacy_json) as f:
                old = json.load(f).get("goals", [])
        except (OSError, ValueError):
            return
        with self.db:
            for g in old:
                self.db.execute("INSERT OR IGNORE INTO goals (id, goal, target, by_date, added) VALUES (?, ?, ?, ?, ?)",
                                (g["id"], g["goal"], g.get("target"), g.get("by"), g.get("added") or dt.date.today().isoformat()))
        os.replace(legacy_json, legacy_json + ".migrated")

    def load(self):
        self.items = []
        for r in self.db.execute("SELECT * FROM goals ORDER BY id"):
            g = {"id": r["id"], "goal": r["goal"], "added": r["added"]}
            if r["target"]:
                g["target"] = r["target"]
            if r["by_date"]:
                g["by"] = r["by_date"]
            self.items.append(g)

    def add(self, text: str, amount: float | None = None, date: str | None = None) -> dict:
        target = round(float(amount), 2) if amount else None
        with self.db:
            cur = self.db.execute("INSERT INTO goals (goal, target, by_date, added) VALUES (?, ?, ?, ?)",
                                  (text.strip(), target, date or None, dt.date.today().isoformat()))
        self.load()
        return next(g for g in self.items if g["id"] == cur.lastrowid)

    def remove(self, gid: int) -> dict | None:
        g = next((g for g in self.items if g["id"] == gid), None)
        if g:
            with self.db:
                self.db.execute("DELETE FROM goals WHERE id = ?", (gid,))
            self.load()
        return g

    def setting(self, key: str) -> str | None:
        r = self.db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return r["value"] if r else None

    def set_setting(self, key: str, value: str):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))

    @property
    def system(self) -> dict:
        return systems.load(self.setting("budget_system"))

    def set_system(self, key: str, rules: str | None = None, name: str | None = None) -> dict:
        d = {"key": key}
        if key == "custom":
            d.update(rules=rules.strip(), name=(name or "my own system").strip())
        last = self.db.execute("SELECT max(id) FROM chat").fetchone()[0] or 0
        d["since_chat"] = last       # earlier chats were advice under the old system
        self.set_setting("budget_system", json.dumps(d))
        return self.system

    def log(self, role: str, content: str):
        with self.db:
            self.db.execute("INSERT INTO chat (role, content) VALUES (?, ?)", (role, content))

    def recent_chat(self, pairs: int = 3) -> list[dict]:
        rows = self.db.execute("SELECT id, role, content FROM chat ORDER BY id DESC LIMIT ?", (pairs * 2,)).fetchall()
        return [dict(r) for r in reversed(rows)]

    def lines(self) -> list[str]:
        out = []
        for g in self.items:
            s = f"#{g['id']} {g['goal']}"
            if g.get("target"):
                s += f" (target ${g['target']:,.2f}"
                s += f" by {g['by']})" if g.get("by") else ")"
            elif g.get("by"):
                s += f" (by {g['by']})"
            out.append(s)
        return out


# ── snapshot ─────────────────────────────────────────────────────────────

FIXED = ("bill", "debt", "credit card", "saving", "loan", "rent", "mortgage", "insurance", "utilit",
         "electric", "water", "internet", "phone", "tax", "emergency", "medical")


def flexible_spending(b: Budget, month: str, n: int = 6):
    """Biggest discretionary categories by average monthly spend over the last 3 full months."""
    first, last = month_add(month, -3), month_add(month, -1)
    spent = b.spending(first, last)
    rows = []
    for c in b.categories():
        name = f"{c['group_name']} {c['name']}".lower()
        if c["system"] or any(w in name for w in FIXED) or c["goal_type"] in ("balance", "by_date"):
            continue
        if spent.get(c["id"]):
            rows.append((c["name"], round(spent[c["id"]] / 3)))
    return sorted(rows, key=lambda r: -r[1])[:n]


def typical_month(b: Budget, month: str | None = None):
    """(income, spending, months) averaged over up to 3 full months before `month`, or None."""
    month = month or this_month()
    full = [r for r in b.income_expense(month_add(month, -3), month_add(month, -1)) if r[1] or r[2]]
    if not full:
        return None
    n = len(full)
    return round(sum(r[1] for r in full) / n), round(sum(r[2] for r in full) / n), n


def _goal_text(c) -> str:
    g = c.goal
    if not g:
        return ""
    t = g.text.format(dollars(g.target))
    if g.underfunded:
        t += f", needs {dollars(g.underfunded)} more"
    return f" [target: {t}]"


def hub_plan() -> list[dict]:
    """Todo-list budget targets joined to categories by an optional `hub` command on PATH (read-only; skipped when absent)."""
    out = subprocess.run([shutil.which("hub"), "sql", "--json",
                          "SELECT target_cents, category_id, category, assigned_cents, done FROM v_budget_plan"],
                         capture_output=True, text=True, timeout=20)
    if out.returncode:
        raise RuntimeError(out.stderr.strip() or "hub failed")
    return json.loads(out.stdout)


def todo_targets_line(b: Budget, month: str) -> str | None:
    """Targets from the todo list, biggest gap first. The hub only reads the main budget, so
    a demo or other file gets nothing; Penny works the same if the hub is missing or fails."""
    if not shutil.which("hub") or os.path.realpath(b.path) != os.path.realpath(default_path()):
        return None
    try:
        rows = [r for r in hub_plan() if not r["done"]]
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
        return None
    if not rows:
        return None
    cats = {c.id: c for g in b.month_view(month).groups for c in g.cats}
    rows.sort(key=lambda r: r["assigned_cents"] - r["target_cents"])
    return "TODO TARGETS (from their todo list, biggest amount still to assign first): " + "; ".join(
        f"{r['category']}: target {dollars(r['target_cents'])}, assigned {dollars(r['assigned_cents'])}, "
        + (f"available {dollars(cats[r['category_id']].m.available)}, " if r["category_id"] in cats else "")
        + f"still to assign {dollars(max(r['target_cents'] - r['assigned_cents'], 0))}" for r in rows)


def snapshot(b: Budget, goals: GoalStore, today: dt.date | None = None) -> str:
    """Plain-text summary of the budget that rides along in the system prompt.

    Kept small on purpose: a 3B model on a CPU reads ~50 tokens/s, so every line here costs
    time on the first message. Details are one tool call away.
    """
    money.CURRENCY = b.get("currency", "$")
    today = today or dt.date.today()
    month = money.month_of(today)
    mv = b.month_view(month)
    out = [f"TODAY: {today.isoformat()} ({today:%A}). Current budget month: {month_label(month)} ({month}).",
           f"Budget name: {b.get('name', 'My Budget')}"]

    out.append(f"Ready to Assign (money not yet given a job; this is NOT income): {dollars(mv.rta)}")
    aom = b.age_of_money()
    if aom is not None:
        out.append(f"Age of Money: {aom} days")

    accts = b.accounts(include_closed=False)
    on = [a for a in accts if a["on_budget"]]
    off = [a for a in accts if not a["on_budget"]]
    if on:
        out.append("Budget accounts: " + "; ".join(
            f"{a['name']} ({'credit card' if a['type'] in CREDIT_TYPES else a['type']}) {dollars(a['balance'])}"
            for a in on))
    if off:
        out.append("Tracking accounts: " + "; ".join(f"{a['name']} {dollars(a['balance'])}" for a in off))
    assets = sum(a["balance"] for a in accts if a["balance"] > 0)
    debts = sum(a["balance"] for a in accts if a["balance"] < 0)
    out.append(f"Net worth: {dollars(assets + debts)} (assets {dollars(assets)}, debts {dollars(debts)})")

    out.append(f"\nCATEGORIES THIS MONTH (assigned / spent / available):")
    for g in mv.groups:
        rows = [c for c in g.cats if c.m.assigned or c.m.activity or c.m.available or c.goal]
        if not rows:
            continue
        out.append(f"{g.name}:")
        for c in rows:
            if c.is_cc:
                out.append(f"- {c.name}: {dollars(c.m.available)} set aside to pay this card")
                continue
            spent = -c.m.activity
            out.append(f"- {c.name}: {dollars(c.m.assigned)} / {dollars(spent)} / {dollars(c.m.available)}"
                       + _goal_text(c))
    over = [c for c in mv.by_id.values() if c.m.available < 0]
    if over:
        need = -sum(c.m.available for c in over)
        groups = {g.id: g.name.lower() for g in mv.groups}

        def is_savings(c):
            name = c.name.lower()
            if "spending" in name:
                return False
            return any(w in f"{groups.get(c.group_id, '')} {name}" for w in
                       ("saving", "emergency", "fund", "rainy", "invest", "retire"))

        # everyday categories first; savings only as a fallback, and labeled so
        spare = sorted((c for c in mv.by_id.values() if c.m.available > 0 and not c.is_cc
                        and not (c.goal and c.goal.kind in ("balance", "by_date"))),
                       key=lambda c: (is_savings(c), -c.m.available))[:4]
        line = (f"OVERSPENT: {', '.join(f'{c.name} {dollars(c.m.available)}' for c in over)} "
                f"(total {dollars(need)} to cover")
        if spare:
            line += "; categories with money that could cover it: " + ", ".join(
                f"{c.name} {dollars(c.m.available)}" + (" (savings, last resort)" if is_savings(c) else "")
                for c in spare)
        out.append(line + ")")
    under = [c for c in mv.by_id.values() if c.goal and c.goal.underfunded]
    if under:
        out.append(f"Underfunded targets total: {dollars(sum(c.goal.underfunded for c in under))}")
    if mv.uncategorized:
        out.append(f"Uncategorized transactions this month: {dollars(mv.uncategorized)}")

    rows = b.income_expense(month_add(month, -3), month)
    if any(i or e for _, i, e in rows):
        out.append("\nINCOME vs SPENDING by month: " + "; ".join(
            f"{m} in {dollars(i)} out {dollars(e)}" for m, i, e in rows))
    tm = typical_month(b, month)
    if tm:
        inc, exp, n = tm
        out.append(f"TYPICAL MONTH (average of {n} full month{'s' * (n != 1)}): "
                   f"income {dollars(inc)}, spending {dollars(exp)}, "
                   f"{'left over' if inc >= exp else 'shortfall'} {dollars(abs(inc - exp))} per month")
    ef = [c for c in mv.by_id.values() if "emergency" in c.name.lower() or "rainy" in c.name.lower()]
    if ef:
        bal = sum(c.m.available for c in ef)
        line = f"EMERGENCY FUND: {dollars(bal)} in {', '.join(c.name for c in ef)}"
        if tm and tm[1]:
            line += f" = {bal / tm[1]:.1f} months of typical spending ({dollars(tm[1])}/month)"
            for n in (3, 6):
                gap = n * tm[1] - bal
                line += (f"; {n} months = {dollars(n * tm[1])}, " +
                         (f"{dollars(gap)} short" if gap > 0 else "fully covered"))
        out.append(line)
    else:
        out.append("EMERGENCY FUND: no emergency fund category yet")
    flex = flexible_spending(b, month)
    if flex:
        out.append("FLEXIBLE SPENDING (3-month average per month, the easiest to cut): " + ", ".join(
            f"{name} {dollars(v)}" for name, v in flex))
    last = month_add(month, -1)
    spent = b.spending(last, last)
    total = sum(spent.values())
    if total:
        names = {c["id"]: c["name"] for c in b.categories()}
        top = sorted(spent.items(), key=lambda kv: -kv[1])[:6]
        out.append(f"LAST MONTH ({month_label(last)}, {last}) spent {dollars(total)}; biggest: " + ", ".join(
            f"{names.get(cid, '?')} {dollars(v)} ({v / total:.0%})" for cid, v in top))

    sched = [s for s in b.scheduled() if s["next_date"] <= (today + dt.timedelta(days=31)).isoformat()]
    if sched:
        out.append("UPCOMING (next 31 days): " + "; ".join(
            f"{s['next_date']} {s['payee'] or s['transfer_name'] or '?'} {dollars(s['amount'])} ({s['frequency']})"
            for s in sched[:10]))

    targets = todo_targets_line(b, month)
    if targets:
        out.append(targets)

    gl = goals.lines()
    out.append("\nTHE PERSON'S SAVED GOALS: " + ("; ".join(gl) if gl else
               "none saved yet. Ask what they are working toward when it fits."))
    return "\n".join(out)


# ── tools ────────────────────────────────────────────────────────────────

# argument names small models reach for, mapped to the real ones
ALIASES = {"target": "goal_amount", "target_amount": "goal_amount", "by_date": "deadline",
           "date": "deadline", "saved": "saved_so_far", "monthly_amount": "monthly_payment", "monthly": "monthly_payment",
           "per_month": "monthly_payment", "amount_per_month": "monthly_payment", "payment": "monthly_payment",
           "amount": "balance", "debt": "balance", "principal": "balance", "interest_rate": "apr", "rate": "apr", "query": "text", "payee": "text",
           "start": "since", "end": "until", "start_month": "first_month", "end_month": "last_month",
           "expr": "expression"}


class Tools:
    def __init__(self, budget: Budget, goals: GoalStore):
        self.b = budget
        self.goals = goals

    # name -> (display name, json schema, method)
    def specs(self):
        cur = this_month()
        months = f"YYYY-MM. This month is {cur}, last month is {month_add(cur, -1)}"
        return [
            ("get_month", "Month budget", "Category-by-category budget for one month: assigned, spent, "
             "available and targets. Use for months other than the current one.",
             {"month": ("string", months)}, ["month"]),
            ("find_transactions", "Search transactions", "Search transactions by payee/memo text, category, "
             "account and date range. Returns matching transactions and their total.",
             {"text": ("string", "words to match in payee or memo, e.g. 'amazon'"),
              "category": ("string", "category name"),
              "account": ("string", "account name"),
              "since": ("string", "start date YYYY-MM-DD or month YYYY-MM"),
              "until": ("string", "end date YYYY-MM-DD"),
              "limit": ("integer", "max rows to return, default 20")}, []),
            ("spending_by_category", "Spending report", "Total spent per category over a range of months, "
             "biggest first, with the monthly average.",
             {"first_month": ("string", months),
              "last_month": ("string", "YYYY-MM, defaults to first_month. For one month, give only first_month")},
             ["first_month"]),
            ("category_history", "Category history", "Month-by-month assigned and spent for one category, "
             "to see what it really costs.",
             {"category": ("string", "category name"), "months": ("integer", "how many months back, default 6")},
             ["category"]),
            ("calculate", "Calculate", "Exact arithmetic. ALWAYS use this instead of doing math yourself. "
             "Supports + - * / ** ( ) and round(), min(), max().",
             {"expression": ("string", "e.g. (5000 - 1200) / 8")}, ["expression"]),
            ("goal_plan", "Goal plan", "For a savings goal with a deadline: how much to set aside each "
             "month, and whether that fits in their typical month.",
             {"goal_amount": ("number", "total dollars wanted, e.g. 5000"),
              "deadline": ("string", "YYYY-MM"),
              "saved_so_far": ("number", "dollars already saved for it, default 0")}, ["goal_amount", "deadline"]),
            ("time_to_goal", "Time to goal", "How many months until a savings goal is reached or a debt is "
             "paid off when putting a fixed amount toward it each month.",
             {"balance": ("number", "the debt balance, or dollars still to save, e.g. 3200"),
              "monthly_payment": ("number", "dollars put toward it each month, e.g. 200"),
              "apr": ("number", "debt only: annual interest rate in percent, e.g. 24")},
             ["balance", "monthly_payment"]),
            ("remember_goal", "Remember goal", "Call this whenever the person says they want, plan or hope to "
             "save for, buy or pay off something, or shares a fact about their income or debts, so you "
             "remember it in future chats.",
             {"goal": ("string", "short description, e.g. 'Emergency fund of 3 months expenses'"),
              "target": ("number", "dollar amount if any"),
              "by_date": ("string", "YYYY-MM if any")}, ["goal"]),
            ("forget_goal", "Forget goal", "Delete a saved goal by its number.",
             {"id": ("integer", "goal number")}, ["id"]),
            ("set_budget_system", "Set budgeting system", "Call this only when the person says which "
             "budgeting method they want to follow from now on. Presets: " + ", ".join(
                 f"{k} ({n})" for k, n in systems.menu()) + ". Anything else: system='custom' with their rules.",
             {"system": ("string", "preset key, e.g. '50-30-20', or 'custom'"),
              "rules": ("string", "custom only: the rules of their system in their words"),
              "name": ("string", "custom only: a short name for it")}, ["system"]),
        ]

    def schemas(self):
        return [{"type": "function", "function": {
            "name": n, "description": d,
            "parameters": {"type": "object",
                           "properties": {k: {"type": t, "description": desc} for k, (t, desc) in p.items()},
                           "required": req}}} for n, _, d, p, req in self.specs()]

    def label(self, name: str) -> str:
        for n, disp, *_ in self.specs():
            if n == name:
                return disp
        return name

    def call(self, name: str, args: dict) -> tuple[object, str]:
        fn = getattr(self, "t_" + name, None)
        if fn is None or name not in {s[0] for s in self.specs()}:
            return {"error": f"unknown tool {name}"}, f"Unknown tool {name}"
        params = inspect.signature(fn).parameters
        args = {(k if k in params else ALIASES.get(k, k)): v for k, v in (args or {}).items() if v not in (None, "")}
        args = {k: v for k, v in args.items() if k in params}      # small models invent extra keys
        missing = [k for k, p in params.items() if p.default is p.empty and k not in args]
        if missing:
            spec = next(sp for sp in self.specs() if sp[0] == name)
            need = {k: spec[3][k][1] for k in missing}
            return ({"error": f"missing argument(s): {', '.join(missing)}", "expected": need},
                    f"Missing {', '.join(missing)}")
        try:
            return fn(**args)
        except TypeError as e:
            return {"error": f"bad arguments: {e}"}, "Bad arguments"
        except (ValueError, ZeroDivisionError, OverflowError) as e:
            return {"error": str(e)}, f"Error: {e}"

    # ── lookups ──
    def _category(self, name: str):
        cats = self.b.categories()
        n = name.strip().lower()
        for c in cats:
            if c["name"].lower() == n:
                return c
        hits = [c for c in cats if n in c["name"].lower() or c["name"].lower() in n]
        if hits:
            return hits[0]
        raise ValueError(f"no category '{name}'. Categories: " + ", ".join(c["name"] for c in cats))

    # ── tool bodies ──
    def t_get_month(self, month):
        m = _month(month)
        mv = self.b.month_view(m)
        cats = []
        for g in mv.groups:
            for c in g.cats:
                if not (c.m.assigned or c.m.activity or c.m.available):
                    continue
                if c.is_cc:
                    cats.append({"group": g.name, "category": c.name, "set_aside_for_card": dollars(c.m.available)})
                    continue
                row = {"group": g.name, "category": c.name, "assigned": dollars(c.m.assigned),
                       "spent": dollars(-c.m.activity), "available": dollars(c.m.available)}
                if c.goal:
                    row["target"] = c.goal.text.format(dollars(c.goal.target))
                    if c.goal.underfunded:
                        row["underfunded"] = dollars(c.goal.underfunded)
                cats.append(row)
        data = {"month": m, "ready_to_assign": dollars(mv.rta), "income": dollars(mv.income),
                "total_assigned": dollars(mv.assigned), "total_spent": dollars(-mv.activity_total),
                "categories": cats}
        return data, f"{month_label(m)}: {len(cats)} categories, {dollars(-mv.activity_total)} spent"

    def t_find_transactions(self, text=None, category=None, account=None, since=None, until=None, limit=20):
        data, summary = self._find(text, category, account, since, until, limit)
        if not data["matches"] and text and (category or account or since or until):
            # small models stack on guessed filters; a payee search should still find the payee
            data, summary = self._find(text, None, None, None, None, limit)
            if data["matches"]:
                data["note"] = ("nothing matched all the filters, so these are ALL transactions matching "
                                f"'{text}' at any date, account or category")
                summary += " (filters relaxed)"
        return data, summary

    def _find(self, text, category, account, since, until, limit):
        rows = self.b.transactions()
        cat = self._category(category) if category else None
        splits = self.b.splits() if cat else {}
        lo, hi = _date(since), _date(until)
        words = (text or "").lower().split()
        out, total = [], 0
        for t in reversed(rows):
            if t["kind"] != "normal" and not t["payee"]:
                continue
            if lo and t["date"] < lo or hi and t["date"] > hi:
                continue
            if account and account.lower() not in t["account_name"].lower():
                continue
            hay = f"{t['payee']} {t['memo']} {t['transfer_name'] or ''}".lower()
            if words and not all(w in hay for w in words):
                continue
            amt, cname = t["amount"], t["category_name"]
            if cat:
                parts = [s for s in splits.get(t["id"], []) if s["category_id"] == cat["id"]]
                if parts:
                    amt, cname = sum(s["amount"] for s in parts), cat["name"]
                elif t["category_id"] != cat["id"]:
                    continue
            total += amt
            out.append({"date": t["date"], "payee": t["payee"] or (f"Transfer: {t['transfer_name']}"
                        if t["transfer_name"] else ""), "amount": dollars(amt),
                        "category": cname or ("Split" if t["id"] in splits else None),
                        "account": t["account_name"], **({"memo": t["memo"]} if t["memo"] else {})})
        n = len(out)
        lim = max(1, min(int(limit), 100))
        data = {"matches": n, "total": dollars(total), "shown": out[:lim]}
        if n > lim:
            data["note"] = f"showing the {lim} most recent of {n}"
        return data, f"Found {n} transaction{'s' * (n != 1)} · {dollars(total)} total"

    def t_spending_by_category(self, first_month, last_month=None):
        a = _month(first_month)
        z = _month(last_month, default=a)
        if a > z:
            a, z = z, a
        spent = self.b.spending(a, z)
        n = len(list(month_range(a, z)))
        names = {c["id"]: (c["name"], c["group_name"]) for c in self.b.categories()}
        rows = sorted(((names.get(cid, ("?", "?")), v) for cid, v in spent.items() if v), key=lambda r: -r[1])
        total = sum(v for _, v in rows)
        data = {"from": a, "to": z, "months": n, "total_spent": dollars(total),
                "monthly_average": dollars(round(total / n)),
                "categories": [{"category": nm, "group": gp, "spent": dollars(v),
                                "per_month": dollars(round(v / n)),
                                "share": f"{v / total:.0%}" if total else "0%"} for (nm, gp), v in rows]}
        return data, f"{dollars(total)} across {len(rows)} categories ({a} to {z})"

    def t_category_history(self, category, months=6):
        c = self._category(category)
        cur = this_month()
        n = max(1, min(int(months), 24))
        states = self.b.timeline(cur)
        hist = []
        for m in month_range(month_add(cur, -(n - 1)), cur):
            cm = states[m].cats.get(c["id"]) if m in states else None
            hist.append({"month": m, "assigned": dollars(cm.assigned if cm else 0),
                         "spent": dollars(-cm.activity if cm else 0),
                         "available": dollars(cm.available if cm else 0)})
        avg = round(sum(max(0, -(states[m].cats[c["id"]].activity))
                        for m in month_range(month_add(cur, -(n - 1)), cur)
                        if m in states and c["id"] in states[m].cats) / n)
        data = {"category": c["name"], "group": c["group_name"], "history": hist,
                "average_spent_per_month": dollars(avg)}
        return data, f"{c['name']}: averages {dollars(avg)}/month over {n} months"

    def t_calculate(self, expression):
        v = safe_eval(str(expression))
        r = round(v, 4) if isinstance(v, float) else v
        return {"expression": expression, "result": r}, f"{expression} = {r:,}"

    def t_goal_plan(self, goal_amount, deadline, saved_so_far=0):
        left = float(goal_amount) - float(saved_so_far)
        if left <= 0:
            return {"done": True, "note": "already reached"}, "Goal already reached"
        today = dt.date.today()
        end = dt.date.fromisoformat(_date(deadline))
        n = (end.year - today.year) * 12 + end.month - today.month
        if n <= 0:
            return {"error": f"the deadline {deadline} has already passed"}, "Deadline already passed"
        per = left / n
        data = {"still_needed": round(left, 2), "months_left": n, "per_month": round(per, 2),
                "per_week": round(per * 12 / 52, 2)}
        tm = typical_month(self.b)
        if tm:
            spare = (tm[0] - tm[1]) / 100
            data["typical_left_over_per_month"] = round(spare, 2)
            data["fits"] = spare >= per
            data["verdict"] = (f"Fits: ${per:,.2f}/month is less than the ${spare:,.2f} usually left over"
                               if spare >= per else
                               f"Tight: needs ${per:,.2f}/month but only ${max(spare, 0):,.2f} is usually left over, "
                               f"so ${per - max(spare, 0):,.2f}/month must come from cuts or more income")
        return data, f"${per:,.2f}/month for {n} months" + ("" if not tm else " · fits" if data["fits"] else " · tight")

    def t_time_to_goal(self, balance, monthly_payment, apr=None):
        left, pay = float(balance), float(monthly_payment)
        if left <= 0:
            return {"done": True}, "Nothing left to go"
        if pay <= 0:
            return {"error": "monthly_payment must be more than 0"}, "monthly_payment must be more than 0"
        r = float(apr or 0) / 100 / 12
        if r:
            if pay <= left * r:
                return ({"error": "that payment doesn't cover the monthly interest, so the debt never shrinks",
                         "monthly_interest": round(left * r, 2)}, "Payment doesn't cover the interest")
            n = math.ceil(-math.log(1 - r * left / pay) / math.log(1 + r))
        else:
            n = math.ceil(left / pay)
        end = money.add_months_to_date(dt.date.today(), n)
        data = {"months": n, "years": round(n / 12, 1), "done_by": end.strftime("%B %Y")}
        if r:
            # simulate so the last, smaller payment isn't counted in full
            bal, paid = left, 0.0
            while bal > 0.005:
                bal *= 1 + r
                p = min(pay, bal)
                bal -= p
                paid += p
            data["total_interest"] = round(paid - left, 2)
        return data, f"{n} months at ${pay:,.2f}/mo → {end:%B %Y}" + (
            f" · ${data['total_interest']:,.2f} interest" if r else "")

    def t_remember_goal(self, goal, target=None, by_date=None):
        g = self.goals.add(goal, target, by_date)
        return {"saved": g}, f"Saved goal #{g['id']}: {g['goal']}"

    def t_forget_goal(self, id):
        g = self.goals.remove(int(id))
        if not g:
            return {"error": f"no goal #{id}"}, f"No goal #{id}"
        return {"removed": g}, f"Removed goal #{g['id']}"

    def t_set_budget_system(self, system, rules=None, name=None):
        key = "custom" if str(system).strip().lower() == "custom" else systems.find(str(system))
        if key is None:
            if not rules:
                return ({"error": f"unknown system '{system}'", "presets": dict(systems.menu()),
                         "hint": "use system='custom' with rules for anything else"}, f"Unknown system {system}")
            key, name = "custom", name or str(system)
        if key == "custom" and not rules:
            return {"error": "custom systems need rules"}, "Missing rules"
        s = self.goals.set_system(key, rules, name)
        return {"now_using": systems.name(s)}, f"Now coaching with {systems.name(s)}"


# ── safe arithmetic ──────────────────────────────────────────────────────

_BIN = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
        ast.Div: lambda a, b: a / b, ast.Pow: lambda a, b: a ** b, ast.Mod: lambda a, b: a % b,
        ast.FloorDiv: lambda a, b: a // b}
_FN = {"round": round, "min": min, "max": max, "abs": abs, "sqrt": math.sqrt, "ceil": math.ceil,
       "floor": math.floor}


def safe_eval(src: str):
    src = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", src.replace("$", ""))     # 1,200 -> 1200.replace("^", "**").replace("×", "*").replace("÷", "/")
    src = re.sub(r"(\d+(?:\.\d+)?)%", r"(\1/100)", src)

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and abs(b) > 1000:
                raise ValueError("exponent too large")
            return _BIN[type(n.op)](a, b)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            return -ev(n.operand) if isinstance(n.op, ast.USub) else ev(n.operand)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FN and not n.keywords:
            return _FN[n.func.id](*[ev(a) for a in n.args])
        raise ValueError("only numbers, + - * / ** % and round/min/max/abs/sqrt are allowed")

    try:
        tree = ast.parse(src.strip(), mode="eval")
    except SyntaxError:
        raise ValueError(f"can't read '{src}' as math")
    return ev(tree)
