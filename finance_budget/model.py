"""Budget storage and the zero-based budgeting engine.

Everything lives in a single SQLite file. The month math follows the classic envelope
rules:

* Income categorized to "Ready to Assign" funds the budget.
* Each category's Available = carried over + assigned + activity.
* Positive Available rolls into next month. Negative Available resets to
  zero next month; cash overspending is taken out of next month's
  Ready to Assign, while credit overspending simply becomes card debt.
* Spending on a credit card from a funded category moves that money into
  the card's payment category. Payments to the card spend it back out.
"""
from __future__ import annotations

import datetime as dt
import math
import os
import sqlite3
import sys
from collections import defaultdict
from dataclasses import dataclass, field

from .money import (add_months_to_date, month_add, month_diff, month_of,
                    month_range, this_month)

ACCOUNT_TYPES = [
    # key, label, on_budget
    ("checking", "Checking", True),
    ("savings", "Savings", True),
    ("cash", "Cash", True),
    ("credit", "Credit Card", True),
    ("loc", "Line of Credit", True),
    ("asset", "Asset (tracking)", False),
    ("investment", "Investment (tracking)", False),
    ("liability", "Loan / Liability (tracking)", False),
]
ACCOUNT_LABEL = {k: label for k, label, _ in ACCOUNT_TYPES}
ON_BUDGET = {k: ob for k, _, ob in ACCOUNT_TYPES}
CREDIT_TYPES = {"credit", "loc"}

GOAL_TYPES = [
    (None, "No target"),
    ("monthly", "Set aside each month"),
    ("refill", "Refill up to each month"),
    ("balance", "Have a balance of"),
    ("by_date", "Have a balance by date"),
    ("income_pct", "Percent of income from"),
]

FREQUENCIES = [
    ("once", "Once"), ("daily", "Daily"), ("weekly", "Weekly"),
    ("biweekly", "Every other week"), ("monthly", "Monthly"),
    ("bimonthly", "Every other month"), ("quarterly", "Every 3 months"),
    ("yearly", "Yearly"),
]
FREQ_LABEL = dict(FREQUENCIES)

DEFAULT_CATEGORIES = [
    ("Bills", ["Rent/Mortgage", "Electric", "Water", "Internet", "Phone", "Insurance"]),
    ("Needs", ["Groceries", "Transportation", "Medical", "Household", "Personal Care"]),
    ("Wants", ["Dining Out", "Entertainment", "Shopping", "Subscriptions", "Hobbies"]),
    ("True Expenses", ["Auto Maintenance", "Home Maintenance", "Clothing", "Gifts", "Annual Fees"]),
    ("Savings Goals", ["Emergency Fund", "Vacation", "New Car"]),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS accounts(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL,
    on_budget INTEGER NOT NULL, closed INTEGER NOT NULL DEFAULT 0,
    sort INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS category_groups(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, sort INTEGER NOT NULL DEFAULT 0,
    hidden INTEGER NOT NULL DEFAULT 0, system TEXT);
CREATE TABLE IF NOT EXISTS categories(
    id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL, name TEXT NOT NULL,
    sort INTEGER NOT NULL DEFAULT 0, hidden INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '', goal_type TEXT, goal_amount INTEGER,
    goal_date TEXT, cc_account_id INTEGER, system TEXT, goal_payee TEXT);
CREATE TABLE IF NOT EXISTS budget(
    month TEXT NOT NULL, category_id INTEGER NOT NULL,
    assigned INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(month, category_id));
CREATE TABLE IF NOT EXISTS transactions(
    id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, date TEXT NOT NULL,
    payee TEXT NOT NULL DEFAULT '', category_id INTEGER,
    memo TEXT NOT NULL DEFAULT '', amount INTEGER NOT NULL,
    cleared TEXT NOT NULL DEFAULT 'u', transfer_account_id INTEGER,
    transfer_txn_id INTEGER, kind TEXT NOT NULL DEFAULT 'normal', import_id TEXT);
CREATE INDEX IF NOT EXISTS ix_txn_account ON transactions(account_id, date);
CREATE INDEX IF NOT EXISTS ix_txn_import ON transactions(account_id, import_id);
CREATE TABLE IF NOT EXISTS subtransactions(
    id INTEGER PRIMARY KEY, txn_id INTEGER NOT NULL, category_id INTEGER,
    amount INTEGER NOT NULL, memo TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_sub_txn ON subtransactions(txn_id);
CREATE TABLE IF NOT EXISTS scheduled(
    id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, next_date TEXT NOT NULL,
    frequency TEXT NOT NULL, payee TEXT NOT NULL DEFAULT '', category_id INTEGER,
    memo TEXT NOT NULL DEFAULT '', amount INTEGER NOT NULL, transfer_account_id INTEGER);
"""


# meta keys that are view preferences, not budget data: undo/redo leaves them alone
PREF_KEYS = ("collapsed", "plan_70_20_10", "name", "currency", "unplanned_dismissed")


def data_dir() -> str:
    """Where your budget lives, always outside the app folder so it never ends up in git.
    macOS: ~/Library/Application Support/Finance Budget. Elsewhere: ~/.local/share/finance-budget."""
    if os.environ.get("FINANCE_BUDGET_DATA"):
        return os.path.expanduser(os.environ["FINANCE_BUDGET_DATA"])
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/Finance Budget")
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "finance-budget")


def default_path() -> str:
    return os.path.join(data_dir(), "budget.db")


def next_occurrence(d: dt.date, freq: str, anchor_day: int | None = None) -> dt.date | None:
    if freq == "once":
        return None
    if freq == "daily":
        return d + dt.timedelta(days=1)
    if freq == "weekly":
        return d + dt.timedelta(weeks=1)
    if freq == "biweekly":
        return d + dt.timedelta(weeks=2)
    months = {"monthly": 1, "bimonthly": 2, "quarterly": 3, "yearly": 12}[freq]
    nd = add_months_to_date(d, months)
    if anchor_day:  # keep the 31st on the 31st when the month allows it
        try:
            nd = nd.replace(day=anchor_day)
        except ValueError:
            pass
    return nd


# ── computed views ───────────────────────────────────────────────────────

@dataclass
class CatMonth:
    carry: int = 0          # left over from last month
    assigned: int = 0
    activity: int = 0
    available: int = 0
    cash_activity: int = 0
    credit_activity: int = 0
    cash_over: int = 0      # cash overspending (red)
    credit_over: int = 0    # credit overspending (yellow)


@dataclass
class MonthState:
    month: str
    cats: dict[int, CatMonth]
    income: int = 0
    assigned: int = 0
    cash_over: int = 0
    uncategorized: int = 0
    earned: int = 0         # income excluding starting balances / adjustments


@dataclass
class Goal:
    kind: str
    target: int
    needed: int        # what this month needs assigned (or total remaining)
    underfunded: int
    progress: float    # 0..1
    text: str


@dataclass
class CatRow:
    id: int
    name: str
    group_id: int
    hidden: bool
    note: str
    is_cc: bool
    cc_account_id: int | None
    m: CatMonth
    goal: Goal | None


@dataclass
class GroupRow:
    id: int
    name: str
    hidden: bool
    system: str | None
    cats: list[CatRow] = field(default_factory=list)

    @property
    def assigned(self):
        return sum(c.m.assigned for c in self.cats)

    @property
    def activity(self):
        return sum(c.m.activity for c in self.cats)

    @property
    def available(self):
        return sum(c.m.available for c in self.cats)


@dataclass
class MonthView:
    month: str
    groups: list[GroupRow]
    rta: int
    income: int
    assigned: int
    assigned_future: int
    overspent_prev: int
    uncategorized: int
    carry_total: int
    activity_total: int
    available_total: int
    by_id: dict[int, CatRow]


class Budget:
    def __init__(self, path: str):
        self.path = path
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.version = 0
        self._timeline = None
        self._aom = None
        self.undo_stack: list[tuple[str, sqlite3.Connection]] = []
        self.redo_stack: list[tuple[str, sqlite3.Connection]] = []
        self.last_taken: list[tuple[str, int]] = []   # (category, amount) auto-assigned by the last save
        self._ensure_system()
        self._data_version = self._read_data_version()

    # ── plumbing ─────────────────────────────────────────────────────────
    def q(self, sql, args=()):
        return self.conn.execute(sql, args).fetchall()

    def q1(self, sql, args=()):
        return self.conn.execute(sql, args).fetchone()

    def x(self, sql, args=()):
        return self.conn.execute(sql, args)

    def changed(self):
        self.conn.commit()
        self.version += 1

    def get(self, key, default=None):
        r = self.q1("SELECT value FROM meta WHERE key=?", (key,))
        return r["value"] if r else default

    def set(self, key, value):
        self.x("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, str(value)))
        self.conn.commit()

    def close(self):
        self.conn.commit()
        self.conn.close()

    def daily_backup(self, keep=14) -> str | None:
        """Copy the budget to backups/<name>-YYYY-MM-DD.db once a day, keeping the newest `keep`."""
        d = os.path.join(os.path.dirname(os.path.abspath(self.path)), "backups")
        stem = os.path.splitext(os.path.basename(self.path))[0]
        dest = os.path.join(d, f"{stem}-{dt.date.today().isoformat()}.db")
        if os.path.exists(dest):
            return None
        os.makedirs(d, exist_ok=True)
        self.conn.commit()
        out = sqlite3.connect(dest)
        try:
            self.conn.backup(out)
        finally:
            out.close()
        os.chmod(dest, 0o600)   # a copy of your money is as private as the budget itself
        old = sorted(f for f in os.listdir(d) if f.startswith(stem + "-") and f.endswith(".db"))
        for f in old[:-keep]:
            os.remove(os.path.join(d, f))
        return dest

    # ── undo / redo (whole-db snapshots: budgets are tiny) ───────────────
    def _snapshot(self):
        snap = sqlite3.connect(":memory:")
        self.conn.commit()
        self.conn.backup(snap)
        return snap

    def _read_data_version(self):
        return self.q1("PRAGMA data_version")[0]

    def sync(self) -> bool:
        """Notice commits from another program (the terminal app, the web page, `finance-budget add`).

        Cached numbers are refreshed. Undo history is dropped, because undo restores a whole
        snapshot and would silently erase whatever the other program just saved.
        """
        version = self._read_data_version()
        if version == self._data_version:
            return False
        self._data_version = version
        for stack in (self.undo_stack, self.redo_stack):
            for _, snap in stack:
                snap.close()
            stack.clear()
        self.version += 1
        return True

    def checkpoint(self, label: str):
        self.undo_stack.append((label, self._snapshot()))
        if len(self.undo_stack) > 60:
            self.undo_stack.pop(0)[1].close()
        for _, s in self.redo_stack:
            s.close()
        self.redo_stack.clear()

    def _swap(self, src, dst):
        if not src:
            return None
        label, snap = src.pop()
        dst.append((label, self._snapshot()))
        # undo is for budget data; view preferences (collapsed groups, plan, name…) stay as they are
        keep = self.q("SELECT key, value FROM meta WHERE key IN (%s)" % ",".join("?" * len(PREF_KEYS)), PREF_KEYS)
        snap.backup(self.conn)
        snap.close()
        self.x("DELETE FROM meta WHERE key IN (%s)" % ",".join("?" * len(PREF_KEYS)), PREF_KEYS)
        self.conn.executemany("INSERT INTO meta(key, value) VALUES(?, ?)", [tuple(r) for r in keep])
        self._ensure_system()
        self.changed()
        return label

    def undo(self):
        self.sync()
        return self._swap(self.undo_stack, self.redo_stack)

    def redo(self):
        self.sync()
        return self._swap(self.redo_stack, self.undo_stack)

    def _migrate(self):
        cols = {r["name"] for r in self.q("PRAGMA table_info(categories)")}
        if "goal_payee" not in cols:
            self.x("ALTER TABLE categories ADD COLUMN goal_payee TEXT")
            self.conn.commit()

    # ── system rows ──────────────────────────────────────────────────────
    def _ensure_system(self):
        g = self.q1("SELECT id FROM category_groups WHERE system='internal'")
        if not g:
            gid = self.x("INSERT INTO category_groups(name, sort, hidden, system) VALUES('Inflow', -100, 1, 'internal')").lastrowid
        else:
            gid = g["id"]
        c = self.q1("SELECT id FROM categories WHERE system='rta'")
        self.rta_id = c["id"] if c else self.x(
            "INSERT INTO categories(group_id, name, system) VALUES(?, 'Ready to Assign', 'rta')", (gid,)).lastrowid
        g = self.q1("SELECT id FROM category_groups WHERE system='cc'")
        self.cc_group_id = g["id"] if g else self.x(
            "INSERT INTO category_groups(name, sort, system) VALUES('Credit Card Payments', -50, 'cc')").lastrowid
        self.conn.commit()

    @property
    def is_new(self) -> bool:
        return self.get("onboarded") is None

    def seed_default_categories(self):
        for gi, (gname, cats) in enumerate(DEFAULT_CATEGORIES):
            gid = self.x("INSERT INTO category_groups(name, sort) VALUES(?, ?)", (gname, gi)).lastrowid
            for ci, cname in enumerate(cats):
                self.x("INSERT INTO categories(group_id, name, sort) VALUES(?, ?, ?)", (gid, cname, ci))
        self.changed()

    # ── accounts ─────────────────────────────────────────────────────────
    def accounts(self, include_closed=True):
        rows = self.q("""
            SELECT a.*, COALESCE(SUM(t.amount), 0) AS balance,
                   COALESCE(SUM(CASE WHEN t.cleared != 'u' THEN t.amount END), 0) AS cleared_balance,
                   COALESCE(SUM(CASE WHEN t.cleared = 'u' THEN t.amount END), 0) AS uncleared_balance
            FROM accounts a LEFT JOIN transactions t ON t.account_id = a.id
            GROUP BY a.id ORDER BY a.closed, a.on_budget DESC, a.sort, a.id""")
        return [r for r in rows if include_closed or not r["closed"]]

    def account(self, aid):
        for a in self.accounts():
            if a["id"] == aid:
                return a
        return None

    def account_by_name(self, name):
        r = self.q1("SELECT * FROM accounts WHERE lower(name)=lower(?)", (name.strip(),))
        return r

    def add_account(self, name, type_, balance=0, date=None):
        on_budget = ON_BUDGET[type_]
        sort = (self.q1("SELECT COALESCE(MAX(sort), 0) + 1 AS s FROM accounts")["s"])
        aid = self.x("INSERT INTO accounts(name, type, on_budget, sort) VALUES(?, ?, ?, ?)",
                     (name, type_, int(on_budget), sort)).lastrowid
        if type_ in CREDIT_TYPES:
            n = self.q1("SELECT COUNT(*) AS n FROM categories WHERE group_id=?", (self.cc_group_id,))["n"]
            self.x("INSERT INTO categories(group_id, name, sort, cc_account_id, system) VALUES(?, ?, ?, ?, 'cc')",
                   (self.cc_group_id, name, n, aid))
        date = (date or dt.date.today()).isoformat()
        cat = None
        if on_budget and (type_ not in CREDIT_TYPES or balance > 0):
            cat = self.rta_id
        self.x("""INSERT INTO transactions(account_id, date, payee, category_id, amount, cleared, kind)
                  VALUES(?, ?, 'Starting Balance', ?, ?, 'c', 'starting')""", (aid, date, cat, balance))
        self.changed()
        return aid

    def update_account(self, aid, name=None, note=None):
        if name is not None:
            self.x("UPDATE accounts SET name=? WHERE id=?", (name, aid))
            self.x("UPDATE categories SET name=? WHERE cc_account_id=?", (name, aid))
        if note is not None:
            self.x("UPDATE accounts SET note=? WHERE id=?", (note, aid))
        self.changed()

    def set_account_closed(self, aid, closed: bool):
        self.x("UPDATE accounts SET closed=? WHERE id=?", (int(closed), aid))
        self.x("UPDATE categories SET hidden=? WHERE cc_account_id=?", (int(closed), aid))
        self.changed()

    def delete_account(self, aid):
        name = self.q1("SELECT name FROM accounts WHERE id=?", (aid,))["name"]
        # Orphan the other side of transfers rather than silently deleting it.
        self.x("""UPDATE transactions SET payee=?, transfer_account_id=NULL, transfer_txn_id=NULL
                  WHERE transfer_account_id=?""", (f"{name} (deleted)", aid))
        self.x("DELETE FROM subtransactions WHERE txn_id IN (SELECT id FROM transactions WHERE account_id=?)", (aid,))
        self.x("DELETE FROM transactions WHERE account_id=?", (aid,))
        self.x("DELETE FROM scheduled WHERE account_id=? OR transfer_account_id=?", (aid, aid))
        cc = self.q1("SELECT id FROM categories WHERE cc_account_id=?", (aid,))
        if cc:
            self.x("DELETE FROM budget WHERE category_id=?", (cc["id"],))
            self.x("DELETE FROM categories WHERE id=?", (cc["id"],))
        self.x("DELETE FROM accounts WHERE id=?", (aid,))
        self.changed()

    # ── categories ───────────────────────────────────────────────────────
    def groups(self, include_system=False):
        rows = self.q("SELECT * FROM category_groups ORDER BY sort, id")
        return [g for g in rows if include_system or g["system"] is None]

    def categories(self):
        """Every category except Ready to Assign, in display order."""
        return self.q("""SELECT c.*, g.name AS group_name FROM categories c
                         JOIN category_groups g ON g.id = c.group_id
                         WHERE c.system IS NULL OR c.system = 'cc'
                         ORDER BY g.sort, g.id, c.sort, c.id""")

    def category(self, cid):
        return self.q1("SELECT * FROM categories WHERE id=?", (cid,))

    def category_name(self, cid):
        if cid is None:
            return ""
        r = self.category(cid)
        return r["name"] if r else "(deleted)"

    def add_group(self, name):
        s = self.q1("SELECT COALESCE(MAX(sort), 0) + 1 AS s FROM category_groups")["s"]
        gid = self.x("INSERT INTO category_groups(name, sort) VALUES(?, ?)", (name, s)).lastrowid
        self.changed()
        return gid

    def add_category(self, group_id, name):
        s = self.q1("SELECT COALESCE(MAX(sort), -1) + 1 AS s FROM categories WHERE group_id=?", (group_id,))["s"]
        cid = self.x("INSERT INTO categories(group_id, name, sort) VALUES(?, ?, ?)", (group_id, name, s)).lastrowid
        self.changed()
        return cid

    def rename_group(self, gid, name):
        self.x("UPDATE category_groups SET name=? WHERE id=?", (name, gid))
        self.changed()

    def rename_category(self, cid, name):
        self.x("UPDATE categories SET name=? WHERE id=?", (name, cid))
        self.changed()

    def set_category_hidden(self, cid, hidden):
        self.x("UPDATE categories SET hidden=? WHERE id=?", (int(hidden), cid))
        self.changed()

    def set_category_note(self, cid, note):
        self.x("UPDATE categories SET note=? WHERE id=?", (note, cid))
        self.changed()

    def set_category_group(self, cid, gid):
        s = self.q1("SELECT COALESCE(MAX(sort), -1) + 1 AS s FROM categories WHERE group_id=?", (gid,))["s"]
        self.x("UPDATE categories SET group_id=?, sort=? WHERE id=?", (gid, s, cid))
        self.changed()

    def set_goal(self, cid, kind, amount=None, date=None, payee=None):
        """Set a category's target. For income_pct, amount is the percent in hundredths
        (2500 = 25%) and payee is a comma-separated list of words to look for in deposits."""
        self.x("UPDATE categories SET goal_type=?, goal_amount=?, goal_date=?, goal_payee=? WHERE id=?",
               (kind, amount if kind else None, date if kind == "by_date" else None,
                payee if kind == "income_pct" else None, cid))
        self.changed()

    def income_from(self, month, payee) -> int:
        """Deposits this month into budget accounts whose payee or memo contains any of the
        comma-separated words in `payee` (case-insensitive). Transfers don't count."""
        terms = [w.strip().lower() for w in (payee or "").split(",") if w.strip()]
        if not terms:
            return 0
        rows = self.q("""SELECT t.payee, t.memo, t.amount FROM transactions t JOIN accounts a ON a.id=t.account_id
                         WHERE a.on_budget=1 AND t.amount > 0 AND t.transfer_account_id IS NULL
                           AND t.kind='normal' AND substr(t.date, 1, 7)=?""", (month,))
        return sum(r["amount"] for r in rows
                   if any(w in f"{r['payee']} {r['memo']}".lower() for w in terms))

    def category_usage(self, cid) -> int:
        a = self.q1("SELECT COUNT(*) AS n FROM transactions WHERE category_id=?", (cid,))["n"]
        b = self.q1("SELECT COUNT(*) AS n FROM subtransactions WHERE category_id=?", (cid,))["n"]
        c = self.q1("SELECT COUNT(*) AS n FROM budget WHERE category_id=? AND assigned != 0", (cid,))["n"]
        return a + b + c

    def delete_category(self, cid, replacement=None):
        """Delete a category, moving its transactions and assignments to replacement."""
        if replacement:
            for r in self.q("SELECT month, assigned FROM budget WHERE category_id=?", (cid,)):
                self.x("""INSERT INTO budget(month, category_id, assigned) VALUES(?, ?, ?)
                          ON CONFLICT(month, category_id) DO UPDATE SET assigned = assigned + excluded.assigned""",
                       (r["month"], replacement, r["assigned"]))
        self.x("UPDATE transactions SET category_id=? WHERE category_id=?", (replacement, cid))
        self.x("UPDATE subtransactions SET category_id=? WHERE category_id=?", (replacement, cid))
        self.x("UPDATE scheduled SET category_id=? WHERE category_id=?", (replacement, cid))
        self.x("DELETE FROM budget WHERE category_id=?", (cid,))
        self.x("DELETE FROM categories WHERE id=?", (cid,))
        self.changed()

    def delete_group(self, gid):
        if self.q1("SELECT COUNT(*) AS n FROM categories WHERE group_id=?", (gid,))["n"]:
            raise ValueError("Move or delete the group's categories first")
        self.x("DELETE FROM category_groups WHERE id=?", (gid,))
        self.changed()

    def move_category(self, cid, delta):
        c = self.category(cid)
        sibs = [r["id"] for r in self.q("SELECT id FROM categories WHERE group_id=? ORDER BY sort, id", (c["group_id"],))]
        i = sibs.index(cid)
        j = i + delta
        if not 0 <= j < len(sibs):
            return False
        sibs[i], sibs[j] = sibs[j], sibs[i]
        for n, s in enumerate(sibs):
            self.x("UPDATE categories SET sort=? WHERE id=?", (n, s))
        self.changed()
        return True

    def move_group(self, gid, delta):
        ids = [g["id"] for g in self.groups()]
        i = ids.index(gid)
        j = i + delta
        if not 0 <= j < len(ids):
            return False
        ids[i], ids[j] = ids[j], ids[i]
        for n, s in enumerate(ids):
            self.x("UPDATE category_groups SET sort=? WHERE id=?", (n, s))
        self.changed()
        return True

    # ── assigning ────────────────────────────────────────────────────────
    def assigned(self, month, cid) -> int:
        r = self.q1("SELECT assigned FROM budget WHERE month=? AND category_id=?", (month, cid))
        return r["assigned"] if r else 0

    def set_assigned(self, month, cid, amount, commit=True):
        if amount:
            self.x("INSERT OR REPLACE INTO budget(month, category_id, assigned) VALUES(?, ?, ?)", (month, cid, amount))
        else:
            self.x("DELETE FROM budget WHERE month=? AND category_id=?", (month, cid))
        if commit:
            self.changed()

    def move_money(self, month, from_cid, to_cid, amount):
        """Move money between categories (None / rta_id means Ready to Assign)."""
        if from_cid and from_cid != self.rta_id:
            self.set_assigned(month, from_cid, self.assigned(month, from_cid) - amount, commit=False)
        if to_cid and to_cid != self.rta_id:
            self.set_assigned(month, to_cid, self.assigned(month, to_cid) + amount, commit=False)
        self.changed()

    # ── transactions ─────────────────────────────────────────────────────
    def transactions(self, account_id=None):
        sql = """SELECT t.*, a.name AS account_name, a.on_budget AS on_budget, a.type AS account_type,
                        c.name AS category_name, ta.name AS transfer_name
                 FROM transactions t JOIN accounts a ON a.id = t.account_id
                 LEFT JOIN categories c ON c.id = t.category_id
                 LEFT JOIN accounts ta ON ta.id = t.transfer_account_id"""
        if account_id is None:
            return self.q(sql + " ORDER BY t.date, t.id")
        return self.q(sql + " WHERE t.account_id=? ORDER BY t.date, t.id", (account_id,))

    def splits(self, txn_id=None):
        if txn_id is not None:
            return self.q("""SELECT s.*, c.name AS category_name FROM subtransactions s
                             LEFT JOIN categories c ON c.id=s.category_id WHERE txn_id=? ORDER BY s.id""", (txn_id,))
        out = defaultdict(list)
        for r in self.q("""SELECT s.*, c.name AS category_name FROM subtransactions s
                           LEFT JOIN categories c ON c.id=s.category_id ORDER BY s.id"""):
            out[r["txn_id"]].append(r)
        return out

    def txn(self, tid):
        return self.q1("SELECT * FROM transactions WHERE id=?", (tid,))

    def save_transaction(self, tid, account_id, date, payee, category_id, memo, amount,
                         cleared="u", transfer_account_id=None, splits=None, kind="normal",
                         import_id=None, commit=True):
        """Insert (tid=None) or update a transaction, keeping transfer pairs in sync.

        For transfers, category_id applies to whichever side is on the budget
        (only meaningful when moving money to/from a tracking account).
        """
        date = date.isoformat() if isinstance(date, dt.date) else date
        old = self.txn(tid) if tid else None
        if transfer_account_id == account_id:
            raise ValueError("Can't transfer an account to itself")
        if transfer_account_id and splits:
            raise ValueError("Transfers can't be split")
        this_cat, pair_cat = category_id, None
        if transfer_account_id:
            here = self.q1("SELECT on_budget FROM accounts WHERE id=?", (account_id,))["on_budget"]
            there = self.q1("SELECT on_budget FROM accounts WHERE id=?", (transfer_account_id,))["on_budget"]
            if here and there:
                this_cat = None
            elif not here and there:
                this_cat, pair_cat = None, category_id
            elif not here and not there:
                this_cat = None
            payee = ""
        if splits:
            this_cat = None
        if old:
            self.x("""UPDATE transactions SET account_id=?, date=?, payee=?, category_id=?, memo=?, amount=?,
                      cleared=?, transfer_account_id=? WHERE id=?""",
                   (account_id, date, payee, this_cat, memo, amount, cleared, transfer_account_id, tid))
        else:
            tid = self.x("""INSERT INTO transactions(account_id, date, payee, category_id, memo, amount, cleared,
                            transfer_account_id, kind, import_id) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                         (account_id, date, payee, this_cat, memo, amount, cleared, transfer_account_id,
                          kind, import_id)).lastrowid
        # transfer pair
        pair_id = old["transfer_txn_id"] if old else None
        if transfer_account_id:
            if pair_id and self.txn(pair_id):
                self.x("""UPDATE transactions SET account_id=?, date=?, category_id=?, memo=?, amount=?,
                          transfer_account_id=?, transfer_txn_id=?, payee='' WHERE id=?""",
                       (transfer_account_id, date, pair_cat, memo, -amount, account_id, tid, pair_id))
            else:
                pair_id = self.x("""INSERT INTO transactions(account_id, date, payee, category_id, memo, amount,
                                    cleared, transfer_account_id, transfer_txn_id) VALUES(?, ?, '', ?, ?, ?, 'u', ?, ?)""",
                                 (transfer_account_id, date, pair_cat, memo, -amount, account_id, tid)).lastrowid
            self.x("UPDATE transactions SET transfer_txn_id=? WHERE id=?", (pair_id, tid))
        else:
            if pair_id:
                self.x("DELETE FROM transactions WHERE id=?", (pair_id,))
            self.x("UPDATE transactions SET transfer_txn_id=NULL WHERE id=?", (tid,))
        # splits
        self.x("DELETE FROM subtransactions WHERE txn_id=?", (tid,))
        for s_cat, s_amt, s_memo in (splits or []):
            self.x("INSERT INTO subtransactions(txn_id, category_id, amount, memo) VALUES(?, ?, ?, ?)",
                   (tid, s_cat, s_amt, s_memo or ""))
        self.last_taken = [] if old else self._take_income_pct(tid)
        if commit:
            self.changed()
        return tid

    def _take_income_pct(self, tid) -> list[tuple[str, int]]:
        """A new deposit to Ready to Assign that matches a category's "percent of income" target
        has that percent assigned to the category right away; the rest stays in Ready to Assign."""
        t = self.q1("""SELECT t.*, a.on_budget FROM transactions t JOIN accounts a ON a.id=t.account_id
                       WHERE t.id=?""", (tid,))
        if (not t["on_budget"] or t["amount"] <= 0 or t["transfer_account_id"] or t["kind"] != "normal"
                or t["category_id"] != self.rta_id):
            return []
        text = f"{t['payee']} {t['memo']}".lower()
        month = t["date"][:7]
        taken = []
        for c in self.q("SELECT id, name, goal_amount, goal_payee FROM categories WHERE goal_type='income_pct'"):
            terms = [w.strip().lower() for w in (c["goal_payee"] or "").split(",") if w.strip()]
            if not c["goal_amount"] or not any(w in text for w in terms):
                continue
            amt = round(t["amount"] * c["goal_amount"] / 10000)
            if amt:
                self.set_assigned(month, c["id"], self.assigned(month, c["id"]) + amt, commit=False)
                taken.append((c["name"], amt))
        return taken

    def delete_transaction(self, tid):
        t = self.txn(tid)
        if not t:
            return
        ids = [tid] + ([t["transfer_txn_id"]] if t["transfer_txn_id"] else [])
        for i in ids:
            self.x("DELETE FROM subtransactions WHERE txn_id=?", (i,))
            self.x("DELETE FROM transactions WHERE id=?", (i,))
        self.changed()

    def set_cleared(self, tid, state):
        self.x("UPDATE transactions SET cleared=? WHERE id=?", (state, tid))
        self.changed()

    def reconcile(self, account_id, actual_cleared: int, date=None):
        """Mark cleared transactions reconciled; add an adjustment if needed."""
        a = self.account(account_id)
        diff = actual_cleared - a["cleared_balance"]
        if diff:
            cat = self.rta_id if a["on_budget"] else None
            self.x("""INSERT INTO transactions(account_id, date, payee, category_id, amount, cleared, kind)
                      VALUES(?, ?, 'Reconciliation Balance Adjustment', ?, ?, 'c', 'adjust')""",
                   (account_id, (date or dt.date.today()).isoformat(), cat, diff))
        self.x("UPDATE transactions SET cleared='r' WHERE account_id=? AND cleared='c'", (account_id,))
        self.set(f"reconciled:{account_id}", dt.date.today().isoformat())
        self.changed()
        return diff

    def payees(self):
        rows = self.q("""SELECT payee, COUNT(*) AS n FROM transactions
                         WHERE payee != '' AND kind = 'normal' GROUP BY payee ORDER BY n DESC, payee""")
        return [r["payee"] for r in rows]

    def last_category_for(self, payee):
        r = self.q1("""SELECT category_id FROM transactions WHERE payee=? AND category_id IS NOT NULL
                       ORDER BY date DESC, id DESC LIMIT 1""", (payee,))
        return r["category_id"] if r else None

    # ── scheduled ────────────────────────────────────────────────────────
    def scheduled(self):
        return self.q("""SELECT s.*, a.name AS account_name, c.name AS category_name, ta.name AS transfer_name
                         FROM scheduled s JOIN accounts a ON a.id=s.account_id
                         LEFT JOIN categories c ON c.id=s.category_id
                         LEFT JOIN accounts ta ON ta.id=s.transfer_account_id
                         ORDER BY s.next_date, s.id""")

    def save_scheduled(self, sid, account_id, next_date, frequency, payee, category_id, memo, amount,
                       transfer_account_id=None):
        nd = next_date.isoformat() if isinstance(next_date, dt.date) else next_date
        args = (account_id, nd, frequency, payee, category_id, memo, amount, transfer_account_id)
        if sid:
            self.x("""UPDATE scheduled SET account_id=?, next_date=?, frequency=?, payee=?, category_id=?,
                      memo=?, amount=?, transfer_account_id=? WHERE id=?""", args + (sid,))
        else:
            sid = self.x("""INSERT INTO scheduled(account_id, next_date, frequency, payee, category_id, memo, amount,
                            transfer_account_id) VALUES(?, ?, ?, ?, ?, ?, ?, ?)""", args).lastrowid
        self.changed()
        return sid

    def delete_scheduled(self, sid):
        self.x("DELETE FROM scheduled WHERE id=?", (sid,))
        self.changed()

    def enter_scheduled(self, sid):
        """Record the next occurrence now and advance the schedule."""
        s = self.q1("SELECT * FROM scheduled WHERE id=?", (sid,))
        self.save_transaction(None, s["account_id"], s["next_date"], s["payee"], s["category_id"],
                              s["memo"], s["amount"], transfer_account_id=s["transfer_account_id"], commit=False)
        d = dt.date.fromisoformat(s["next_date"])
        nd = next_occurrence(d, s["frequency"], d.day)
        if nd is None:
            self.x("DELETE FROM scheduled WHERE id=?", (sid,))
        else:
            self.x("UPDATE scheduled SET next_date=? WHERE id=?", (nd.isoformat(), sid))
        self.changed()

    def process_scheduled(self, today=None) -> int:
        """Enter every scheduled transaction that has come due."""
        today = (today or dt.date.today()).isoformat()
        n = 0
        for _ in range(1000):
            due = self.q("SELECT id FROM scheduled WHERE next_date <= ?", (today,))
            if not due:
                break
            for r in due:
                self.enter_scheduled(r["id"])
                n += 1
        return n

    # ── the engine ───────────────────────────────────────────────────────
    def _months_span(self):
        r = self.q1("""SELECT MIN(m) AS lo, MAX(m) AS hi FROM (
                         SELECT substr(date, 1, 7) AS m FROM transactions
                         UNION ALL SELECT month FROM budget)""")
        return r["lo"], r["hi"]

    def timeline(self, through: str) -> dict[str, MonthState]:
        if self._timeline and self._timeline[0] == self.version and self._timeline[1] >= through:
            return self._timeline[2]
        lo, hi = self._months_span()
        start = min(filter(None, [lo, through]))
        end = max(filter(None, [hi, through, this_month()]))

        accts = {r["id"]: r for r in self.q("SELECT * FROM accounts")}
        cats = self.q("""SELECT c.*, g.system AS gsystem FROM categories c
                         JOIN category_groups g ON g.id=c.group_id WHERE c.system IS NULL OR c.system='cc'""")
        regular = [c["id"] for c in cats if c["system"] is None]
        cc_cats = [c["id"] for c in cats if c["system"] == "cc"]
        cc_by_acct = {c["cc_account_id"]: c["id"] for c in cats if c["system"] == "cc"}
        known = set(regular) | set(cc_cats)
        cc_set = set(cc_cats)
        subs = defaultdict(list)
        for s in self.q("SELECT txn_id, category_id, amount FROM subtransactions"):
            subs[s["txn_id"]].append((s["category_id"], s["amount"]))

        cash = defaultdict(lambda: defaultdict(int))
        credit = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
        pay = defaultdict(lambda: defaultdict(int))
        income = defaultdict(int)
        earned = defaultdict(int)
        uncat = defaultdict(int)
        for t in self.q("SELECT id, account_id, date, amount, category_id, transfer_account_id, kind FROM transactions"):
            a = accts.get(t["account_id"])
            if not a or not a["on_budget"]:
                continue
            m = t["date"][:7]
            is_credit = a["type"] in CREDIT_TYPES
            if t["transfer_account_id"]:
                other = accts.get(t["transfer_account_id"])
                if other and other["on_budget"]:
                    if is_credit and a["id"] in cc_by_acct:
                        pay[m][cc_by_acct[a["id"]]] -= t["amount"]
                    continue
            for cid, amt in subs.get(t["id"]) or [(t["category_id"], t["amount"])]:
                if cid == self.rta_id:
                    income[m] += amt
                    if t["kind"] == "normal":
                        earned[m] += amt
                elif cid is None or cid not in known:
                    if t["kind"] != "starting":
                        uncat[m] += 1
                elif is_credit and cid not in cc_set:
                    credit[m][cid][a["id"]] += amt
                else:
                    cash[m][cid] += amt

        assigned = defaultdict(dict)
        for r in self.q("SELECT month, category_id, assigned FROM budget"):
            assigned[r["month"]][r["category_id"]] = r["assigned"]

        carry = defaultdict(int)
        states = {}
        for m in month_range(start, end):
            rows = {}
            funded = defaultdict(int)
            over_total = 0
            asg_m = assigned.get(m, {})
            for cid in regular:
                cact = cash[m].get(cid, 0)
                kacts = credit[m].get(cid, {})
                kact = sum(kacts.values())
                asg = asg_m.get(cid, 0)
                avail = carry[cid] + asg + cact + kact
                cash_over = credit_over = 0
                if avail < 0:
                    over = -avail
                    cash_over = min(over, max(0, -cact))
                    credit_over = min(over - cash_over, max(0, -kact))
                    cash_over += over - cash_over - credit_over
                left = credit_over
                for acct_id, amt in kacts.items():
                    spend = -amt
                    if spend > 0 and left > 0:
                        take = min(spend, left)
                        spend -= take
                        left -= take
                    if acct_id in cc_by_acct:
                        funded[cc_by_acct[acct_id]] += spend
                rows[cid] = CatMonth(carry[cid], asg, cact + kact, avail, cact, kact, cash_over, credit_over)
                over_total += cash_over
                carry[cid] = max(avail, 0)
            for cid in cc_cats:
                asg = asg_m.get(cid, 0)
                act = pay[m].get(cid, 0) + funded.get(cid, 0) + cash[m].get(cid, 0)
                avail = carry[cid] + asg + act
                cash_over = -avail if avail < 0 else 0
                rows[cid] = CatMonth(carry[cid], asg, act, avail, act, 0, cash_over, 0)
                over_total += cash_over
                carry[cid] = max(avail, 0)
            # assignments to deleted / unknown categories still consume money
            asg_total = sum(asg_m.values())
            states[m] = MonthState(m, rows, income.get(m, 0), asg_total, over_total, uncat.get(m, 0),
                                   earned.get(m, 0))
        self._timeline = (self.version, end, states)
        return states

    def rta(self, month: str) -> tuple[int, dict]:
        """Ready to Assign as seen from `month`, plus its breakdown."""
        states = self.timeline(month)
        total_assigned = self.q1("SELECT COALESCE(SUM(assigned), 0) AS s FROM budget")["s"]
        inc = sum(s.income for m, s in states.items() if m <= month)
        over_prev = sum(s.cash_over for m, s in states.items() if m < month)
        asg_before = sum(s.assigned for m, s in states.items() if m < month)
        asg_month = states[month].assigned if month in states else 0
        asg_future = total_assigned - asg_before - asg_month
        inc_before = sum(s.income for m, s in states.items() if m < month)
        over_before_prev = sum(s.cash_over for m, s in states.items() if m < month_add(month, -1))
        leftover = inc_before - asg_before - over_before_prev
        rta = inc - total_assigned - over_prev
        prev = states.get(month_add(month, -1))
        return rta, {
            "leftover": leftover,                       # unassigned money from earlier months
            "income": states[month].income if month in states else 0,
            "overspent_prev": prev.cash_over if prev else 0,
            "assigned": asg_month,
            "assigned_future": asg_future,
        }

    def month_view(self, month: str, show_hidden=False) -> MonthView:
        states = self.timeline(month)
        st = states.get(month) or MonthState(month, {})
        rta, parts = self.rta(month)
        cats = self.q("SELECT * FROM categories WHERE system IS NULL OR system='cc' ORDER BY sort, id")
        by_group = defaultdict(list)
        for c in cats:
            by_group[c["group_id"]].append(c)
        groups, by_id = [], {}
        for g in self.groups(include_system=True):
            if g["system"] == "internal":
                continue
            gr = GroupRow(g["id"], g["name"], bool(g["hidden"]), g["system"])
            for c in by_group.get(g["id"], []):
                cm = st.cats.get(c["id"], CatMonth())
                if c["hidden"] and not show_hidden and not cm.available:
                    continue
                income = self.income_from(month, c["goal_payee"]) if c["goal_type"] == "income_pct" else 0
                row = CatRow(c["id"], c["name"], g["id"], bool(c["hidden"]), c["note"], c["system"] == "cc",
                             c["cc_account_id"], cm, self._goal(c, cm, month, income))
                gr.cats.append(row)
                by_id[c["id"]] = row
            if g["system"] == "cc" and not gr.cats:
                continue
            groups.append(gr)
        all_rows = list(by_id.values())
        return MonthView(
            month=month, groups=groups, rta=rta, income=parts["income"], assigned=parts["assigned"],
            assigned_future=parts["assigned_future"], overspent_prev=parts["overspent_prev"],
            uncategorized=st.uncategorized,
            carry_total=sum(r.m.carry for r in all_rows),
            activity_total=sum(r.m.activity for r in all_rows),
            available_total=sum(r.m.available for r in all_rows),
            by_id=by_id)

    @staticmethod
    def _goal(c, cm: CatMonth, month: str, income: int = 0) -> Goal | None:
        kind, amt = c["goal_type"], c["goal_amount"] or 0
        if not kind or amt <= 0:
            return None
        start_bal = cm.carry + cm.assigned
        if kind == "income_pct":
            # amt is the percent in hundredths; the target is that share of this month's matching deposits
            needed = round(income * amt / 10000)
            under = max(0, needed - cm.assigned)
            prog = cm.assigned / needed if needed else 1.0
            pct = f"{amt / 100:g}%"
            text = f"Set aside {pct} of {c['goal_payee']} income ({{}} this month)"
            return Goal(kind, needed, needed, under, max(0.0, min(1.0, prog)), text)
        if kind == "monthly":
            under = max(0, amt - cm.assigned)
            prog = cm.assigned / amt
            text = "Set aside {} each month"
            needed = amt
        elif kind == "refill":
            under = max(0, amt - start_bal)
            prog = start_bal / amt
            text = "Refill up to {} each month"
            needed = amt
        elif kind == "balance":
            under = max(0, amt - start_bal)
            prog = start_bal / amt
            text = "Have a balance of {}"
            needed = amt
        else:  # by_date
            gm = (c["goal_date"] or month)[:7]
            left = month_diff(month, gm) + 1
            remaining = amt - cm.carry
            if left <= 0:
                needed = max(0, remaining)
            else:
                needed = max(0, math.ceil(remaining / left))
            under = max(0, needed - cm.assigned)
            prog = start_bal / amt
            text = "Have {} by " + (c["goal_date"] or "")
        return Goal(kind, amt, needed, under, max(0.0, min(1.0, prog)), text)

    # ── auto-assign helpers ──────────────────────────────────────────────
    def assigned_last(self, month, cid):
        return self.assigned(month_add(month, -1), cid)

    def spent_last(self, month, cid):
        st = self.timeline(month).get(month_add(month, -1))
        return max(0, -st.cats[cid].activity) if st and cid in st.cats else 0

    def avg_assigned(self, month, cid, n=3):
        return round(sum(self.assigned(month_add(month, -i), cid) for i in range(1, n + 1)) / n)

    def avg_spent(self, month, cid, n=3):
        states = self.timeline(month)
        tot = 0
        for i in range(1, n + 1):
            st = states.get(month_add(month, -i))
            if st and cid in st.cats:
                tot += max(0, -st.cats[cid].activity)
        return round(tot / n)

    # ── age of money ─────────────────────────────────────────────────────
    def age_of_money(self) -> int | None:
        """Average age (days) of the last 10 cash outflows, FIFO-matched to inflows."""
        if self._aom and self._aom[0] == self.version:
            return self._aom[1]
        accts = {r["id"]: r for r in self.q("SELECT * FROM accounts")}

        def is_cash(aid):
            a = accts.get(aid)
            return bool(a and a["on_budget"] and a["type"] not in CREDIT_TYPES)

        inflows, ages = [], []
        head = 0
        for t in self.q("SELECT account_id, date, amount, transfer_account_id FROM transactions ORDER BY date, id"):
            if not is_cash(t["account_id"]):
                continue
            if t["transfer_account_id"] and is_cash(t["transfer_account_id"]):
                continue
            d = dt.date.fromisoformat(t["date"])
            if t["amount"] > 0:
                inflows.append([d, t["amount"]])
            elif t["amount"] < 0:
                need = -t["amount"]
                weighted = 0
                used = 0
                while need > 0 and head < len(inflows):
                    take = min(need, inflows[head][1])
                    weighted += take * (d - inflows[head][0]).days
                    used += take
                    need -= take
                    inflows[head][1] -= take
                    if inflows[head][1] == 0:
                        head += 1
                if used:
                    ages.append(weighted / used)
        result = round(sum(ages[-10:]) / len(ages[-10:])) if len(ages) >= 1 else None
        self._aom = (self.version, result)
        return result

    # ── reports ──────────────────────────────────────────────────────────
    def spending(self, first: str, last: str):
        """{category_id: spent} over the month range, regular categories only."""
        states = self.timeline(last)
        cc = {r["id"] for r in self.q("SELECT id FROM categories WHERE system='cc'")}
        out = defaultdict(int)
        for m in month_range(first, last):
            st = states.get(m)
            if not st:
                continue
            for cid, cm in st.cats.items():
                if cid not in cc and cm.activity < 0:
                    out[cid] += -cm.activity
        return out

    def income_expense(self, first: str, last: str):
        states = self.timeline(last)
        cc = {r["id"] for r in self.q("SELECT id FROM categories WHERE system='cc'")}
        rows = []
        for m in month_range(first, last):
            st = states.get(m)
            inc = st.earned if st else 0
            exp = sum(-cm.activity for cid, cm in st.cats.items() if cid not in cc) if st else 0
            rows.append((m, inc, exp))
        while len(rows) > 1 and not rows[0][1] and not rows[0][2]:
            rows.pop(0)
        return rows

    def net_worth(self, first: str, last: str):
        rows = self.q("""SELECT substr(date, 1, 7) AS m, account_id, SUM(amount) AS s
                         FROM transactions GROUP BY m, account_id ORDER BY m""")
        bal = defaultdict(int)
        out = []
        it = iter(rows)
        pending = next(it, None)
        lo = rows[0]["m"] if rows else first
        for m in month_range(min(lo, first), last):
            while pending and pending["m"] <= m:
                bal[pending["account_id"]] += pending["s"]
                pending = next(it, None)
            if m >= first and (bal or out):
                assets = sum(v for v in bal.values() if v > 0)
                debts = sum(v for v in bal.values() if v < 0)
                out.append((m, assets, debts))
        return out

