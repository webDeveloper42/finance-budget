"""Import transactions from files you download from your bank (CSV / OFX / QFX)
and export everything back out to CSV. No bank connections, ever."""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import os
import re
from dataclasses import dataclass

from .model import CREDIT_TYPES
from .money import parse_amount

DATE_FORMATS = ["%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%d/%m/%Y", "%d.%m.%Y", "%Y/%m/%d", "%Y%m%d",
                "%b %d, %Y", "%d %b %Y"]

COLS = {
    "date": ["date", "transaction date", "posted date", "posting date", "posted", "trans. date", "booking date"],
    "payee": ["payee", "description", "name", "merchant", "details", "transaction description", "counterparty"],
    "memo": ["memo", "notes", "note", "reference", "category"],
    "amount": ["amount", "transaction amount", "value"],
    "outflow": ["outflow", "debit", "withdrawal", "withdrawals", "money out", "paid out", "debit amount"],
    "inflow": ["inflow", "credit", "deposit", "deposits", "money in", "paid in", "credit amount"],
    "type": ["credit/debit indicator", "debit/credit", "transaction type", "cr/dr", "dr/cr", "type"],
    "status": ["status"],
    "balance": ["running bal", "running balance", "balance"],
}
MONEY_RE = re.compile(r"[-+(]?\s*[$€£]?\s*-?[\d,]*\.?\d+\s*\)?-?")


@dataclass
class Row:
    date: dt.date
    payee: str
    memo: str
    amount: int
    import_id: str
    duplicate: bool = False
    pending: bool = False
    entered: bool = False  # duplicate of a transaction you typed in yourself
    balance: int | None = None  # the bank's running balance after this row, when the file has one
    counted: bool = False  # already included in the account's starting balance


def _find(headers, names):
    low = [h.strip().lower() for h in headers]
    for n in names:
        if n in low:
            return low.index(n)
    for n in names:
        for i, h in enumerate(low):
            if n in h:
                return i
    return None


def _date_parser(values):
    """A function parsing every value in `values` to a date; a trailing time ("2026-10-02 14:33") is ignored."""
    for norm in (str.strip, lambda v: re.split(r"[\sT]", v.strip())[0]):
        vals = [norm(v) for v in values]
        for f in DATE_FORMATS:
            try:
                for v in vals:
                    dt.datetime.strptime(v, f)
            except ValueError:
                continue
            return lambda v, f=f, norm=norm: dt.datetime.strptime(norm(v), f).date()
    raise ValueError("Couldn't recognise the date format in this file")


def _money(s):
    s = (s or "").strip()
    if not s:
        return 0
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    if s.endswith("-"):
        neg, s = True, s[:-1]
    v = parse_amount(s.replace(" ", ""))
    return -v if neg else v


def _ids(rows):
    """Stable import ids: date|amount|payee plus an occurrence counter."""
    seen = {}
    for r in rows:
        key = f"{r.date.isoformat()}|{r.amount}|{r.payee.lower()}"
        seen[key] = seen.get(key, 0) + 1
        if not r.import_id:
            r.import_id = hashlib.sha1(f"{key}|{seen[key]}".encode()).hexdigest()[:16]
    return rows


def _guess_header(rows):
    """Header for a file without one (e.g. Wells Fargo): find the date, amount and description columns by content."""
    sample = rows[:30]
    n = max(len(r) for r in sample)

    def col(i):
        return [r[i].strip() if i < len(r) else "" for r in sample]

    date_i = amt_i = None
    for i in range(n):
        vals = col(i)
        if date_i is None and all(vals):
            try:
                _date_parser(vals)
                date_i = i
                continue
            except ValueError:
                pass
        if amt_i is None and all(vals) and all(MONEY_RE.fullmatch(v) for v in vals):
            amt_i = i
    if date_i is None or amt_i is None:
        raise ValueError("No 'Date' column found. The CSV needs a header row with Date, Payee/Description "
                         "and Amount (or Debit/Credit).")
    text = [i for i in range(n) if i not in (date_i, amt_i)]
    payee_i = max(text, key=lambda i: sum(len(v) for v in col(i)), default=None)
    head = [""] * n
    head[date_i], head[amt_i] = "Date", "Amount"
    if payee_i is not None:
        head[payee_i] = "Description"
    return head


def parse_csv(text: str) -> list[Row]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        raise ValueError("The file is empty")
    # header = first row that contains something date-like as a column name
    hi = next((i for i, r in enumerate(rows[:15]) if _find(r, COLS["date"]) is not None), None)
    if hi is None:
        head, body = _guess_header(rows), rows
    else:
        head, body = rows[hi], rows[hi + 1:]
    c = {k: _find(head, v) for k, v in COLS.items()}
    if c["amount"] is None and c["outflow"] is None and c["inflow"] is None:
        raise ValueError("No Amount or Debit/Credit columns found")
    if c["memo"] == c["payee"]:
        c["memo"] = None
    if c["type"] in (c["payee"], c["amount"], c["outflow"], c["inflow"]):
        c["type"] = None
    if c["balance"] in (c["payee"], c["amount"], c["outflow"], c["inflow"]):
        c["balance"] = None

    def cell(r, k):
        i = c[k]
        return r[i] if i is not None and i < len(r) else ""

    # skip summary lines with no amount (e.g. Bank of America's "Beginning balance" row)
    body = [r for r in body if cell(r, "date").strip()
            and any(cell(r, k).strip() for k in ("amount", "outflow", "inflow"))]
    parse_date = _date_parser([cell(r, "date") for r in body]) if body else None
    out = []
    for r in body:
        if c["amount"] is not None:
            amt = _money(cell(r, "amount"))
        else:
            amt = abs(_money(cell(r, "inflow"))) - abs(_money(cell(r, "outflow")))
        payee, memo = cell(r, "payee").strip(), cell(r, "memo").strip()
        bal = cell(r, "balance").strip()
        out.append(Row(parse_date(cell(r, "date")), payee or memo, memo if payee else "", amt, "",
                       pending="pending" in cell(r, "status").lower(),
                       balance=_money(bal) if MONEY_RE.fullmatch(bal) else None))
    # unsigned amounts with a Debit/Credit column next to them
    if c["type"] is not None and c["amount"] is not None and all(o.amount >= 0 for o in out):
        for o, r in zip(out, body):
            kind = cell(r, "type").strip().lower()
            if kind.startswith(("debit", "dr", "withdrawal")):
                o.amount = -o.amount
    return _ids(out)


def parse_ofx(text: str) -> list[Row]:
    out = []
    for block in re.findall(r"<STMTTRN>(.*?)(?:</STMTTRN>|(?=<STMTTRN>)|(?=</BANKTRANLIST>))", text, re.S | re.I):
        def tag(name):
            m = re.search(rf"<{name}>([^<\r\n]*)", block, re.I)
            return m.group(1).strip() if m else ""
        d = tag("DTPOSTED")[:8]
        if not d:
            continue
        name = tag("NAME") or tag("PAYEE")
        out.append(Row(dt.date(int(d[:4]), int(d[4:6]), int(d[6:8])), name, tag("MEMO"),
                       parse_amount(tag("TRNAMT")), ("ofx:" + tag("FITID")) if tag("FITID") else ""))
    if not out:
        raise ValueError("No transactions found in OFX file")
    return _ids(out)


def read_file(path: str) -> list[Row]:
    path = os.path.expanduser(path)
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        text = f.read()
    if path.lower().endswith((".ofx", ".qfx")) or "<OFX>" in text[:2000].upper():
        return parse_ofx(text)
    return parse_csv(text)


def recent_files(folder="~/Downloads", limit=15):
    """Bank files in `folder`, newest first: [(path, modified datetime)]."""
    folder = os.path.expanduser(folder)
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    out = []
    for n in names:
        p = os.path.join(folder, n)
        if n.lower().endswith((".csv", ".ofx", ".qfx")) and os.path.isfile(p):
            out.append((p, dt.datetime.fromtimestamp(os.path.getmtime(p))))
    return sorted(out, key=lambda t: t[1], reverse=True)[:limit]


# a transaction you typed in matches a bank row with the same amount this many days apart
# (you log a paycheck on payday, the bank posts it a day or two later)
MATCH_DAYS = 5


def mark_counted(budget, account_id, rows: list[Row], invert=False) -> list[Row]:
    """Flag the rows the starting balance already includes: you typed in the bank balance, and the file's running
    balance reaches that amount after some rows (charges posted on or after the start date). Every later file that
    reaches back that far has the same rows, so this is checked on each import, not only the first: the match
    counts only if none of the rows up to it were imported before.
    Only trusted when the running balances agree with the amounts, so a coincidental match isn't used."""
    sb = budget.q1("SELECT amount FROM transactions WHERE account_id=? AND kind='starting'", (account_id,))
    if not sb or len(rows) < 2 or any(r.balance is None for r in rows):
        return rows
    target = -sb["amount"] if invert else sb["amount"]

    def chained(seq):
        return all(seq[i].balance - seq[i - 1].balance == seq[i].amount for i in range(1, len(seq)))

    seq = rows if chained(rows) else rows[::-1] if chained(rows[::-1]) else None  # oldest first, or newest first
    if seq is None:
        return rows
    upto = next((i for i, r in enumerate(seq) if r.balance == target), None)
    if upto is None:
        return rows
    imported = {t["import_id"] for t in budget.q("SELECT import_id FROM transactions WHERE account_id=? "
                                                 "AND import_id IS NOT NULL", (account_id,))}
    if any(r.import_id in imported for r in seq[:upto + 1]):
        return rows  # the balance came back to that amount later on, after transactions already imported
    for r in seq[:upto + 1]:
        r.counted = r.duplicate = True
    return rows


def mark_duplicates(budget, account_id, rows: list[Row], invert=False) -> list[Row]:
    """Flag rows already in the account: imported before, an exact twin of one there (same payee, date and amount),
    entered by hand (same amount, date within MATCH_DAYS), or included in the starting balance (mark_counted).
    `invert` is the sign flip the import will use, so amounts compare correctly."""
    mark_counted(budget, account_id, rows, invert)
    txns = budget.q("""SELECT id, date, payee, amount, import_id FROM transactions
                       WHERE account_id=? AND kind != 'starting'""", (account_id,))
    by_import = {t["import_id"]: t["id"] for t in txns if t["import_id"]}
    used = set()
    for r in rows:
        if r.import_id in by_import:
            r.duplicate = True
            used.add(by_import[r.import_id])
    # exact duplicates: each transaction already in the account cancels out one identical row in the file
    exact = {}
    for t in txns:
        if t["id"] not in used:
            exact.setdefault((t["date"], t["payee"].strip().lower(), t["amount"]), []).append(t)
    for r in rows:
        if r.duplicate:
            continue
        twins = exact.get((r.date.isoformat(), r.payee.strip().lower(), -r.amount if invert else r.amount))
        if twins:
            t = twins.pop()
            used.add(t["id"])
            r.duplicate = True
            r.entered = t["import_id"] is None
    manual = [[dt.date.fromisoformat(t["date"]), t["amount"]] for t in txns
              if t["import_id"] is None and t["id"] not in used]
    # exact dates first, so a nearby twin doesn't steal another row's match
    for window in (0, MATCH_DAYS):
        for r in rows:
            if r.duplicate:
                continue
            amt = -r.amount if invert else r.amount
            near = [m for m in manual if m[1] == amt and abs((m[0] - r.date).days) <= window]
            if near:
                manual.remove(min(near, key=lambda m: abs((m[0] - r.date).days)))
                r.duplicate = r.entered = True
    return rows


def is_first_import(budget, account_id) -> bool:
    """True until a bank file has been imported into this account."""
    return budget.q1("SELECT 1 AS x FROM transactions WHERE account_id=? AND import_id IS NOT NULL LIMIT 1",
                     (account_id,)) is None


def default_start(budget, account_id, rows: list[Row]) -> dt.date:
    """Where a first import should begin: the account's starting balance date if the file reaches back past it
    (older transactions are already counted in that balance), else the file's first day."""
    first = min(r.date for r in rows)
    sb = budget.q1("SELECT date FROM transactions WHERE account_id=? AND kind='starting'", (account_id,))
    sb = dt.date.fromisoformat(sb["date"]) if sb else None
    return sb if sb and first < sb <= max(r.date for r in rows) else first


def since(rows: list[Row], start: dt.date | None) -> list[Row]:
    return [r for r in rows if start is None or r.date >= start]


# ── categories from payee history ────────────────────────────────────────
_NOISE = re.compile(r"^(pos|debit card|dbt crd|checkcard( \d+)?|purchase( authorized)?( on \d+/\d+)?|recurring"
                    r"|ach (debit|credit)|sq ?\*|tst ?\*|pp ?\*|sp ?\*|paypal ?\*)\s*")


def payee_key(payee: str) -> str:
    """'STARBUCKS STORE 12345 SEATTLE WA' and 'Starbucks Store 678' both become 'starbucks store'."""
    s = payee.lower().strip()
    prev = None
    while prev != s:
        prev, s = s, _NOISE.sub("", s, count=1)
    if "*" in s.strip("*"):
        s = s.split("*")[0]
    s = re.sub(r"#?\d+", " ", s)
    words = re.sub(r"[^a-z&']+", " ", s).split()
    return " ".join(words[:2])


# too common to identify a payee on their own
GENERIC_WORDS = {"payment", "transfer", "online", "check", "deposit", "direct", "mobile", "withdrawal", "purchase",
                 "debit", "credit", "interest", "atm", "card", "bank", "service", "autopay", "the", "fee", "refund"}


class PayeeMemory:
    """The most recent category used for each payee, matched exactly or by a cleaned-up name.
    `deposits` only remembers money coming in, so income isn't filed under a spending category."""

    def __init__(self, budget, deposits=False):
        self.exact, self.fuzzy = {}, {}
        for r in budget.q(f"""SELECT payee, category_id FROM transactions
                              WHERE category_id IS NOT NULL AND payee != '' {"AND amount > 0" if deposits else ""}
                              ORDER BY date DESC, id DESC"""):
            self.exact.setdefault(r["payee"].lower(), r["category_id"])
            k = payee_key(r["payee"])
            if k:
                self.fuzzy.setdefault(k, r["category_id"])

    def same_payee(self, payee):
        return self.exact.get(payee.lower())

    def similar_payee(self, payee):
        k = payee_key(payee)
        if len(k) < 4:
            return None
        if k in self.fuzzy:
            return self.fuzzy[k]
        first = k.split()[0]
        if len(first) < 4 or first in GENERIC_WORDS:
            return None
        for known, cid in self.fuzzy.items():
            if known.split()[0] == first:
                return cid
        return None


def _words(s):
    return " " + re.sub(r"[^a-z0-9&']+", " ", s.lower()).strip() + " "


class CategoryNames:
    """Finds a category whose name appears in the bank's description: 'UBER *TRIP' → Uber, 'MINT MOBILE' → Mint Mobile."""

    def __init__(self, budget):
        self.names = []
        for c in budget.categories():
            if c["system"] or c["hidden"]:
                continue
            for part in {c["name"], *re.split(r"\s*/\s*", c["name"])}:  # "Rent/Mortgage" → rent, mortgage
                n = _words(part)
                if len(n.strip()) >= 3:
                    self.names.append((n, c["id"]))
        self.names.sort(key=lambda t: -len(t[0]))  # longest (most specific) name wins

    def match(self, payee):
        text = _words(payee)
        return next((cid for n, cid in self.names if n in text), None)


def suggest_flip(budget, account_id, rows: list[Row]) -> bool:
    """Credit card files that list charges as positive numbers (Amex, Discover…) need their signs flipped."""
    a = budget.account(account_id)
    if not a or a["type"] not in CREDIT_TYPES:
        return False
    return sum(r.amount > 0 for r in rows) > sum(r.amount < 0 for r in rows)


def plan_import(budget, account_id, rows: list[Row], invert=None):
    """[(row, amount, category_id)] for the rows that will be imported. invert=None decides automatically."""
    if invert is None:
        invert = suggest_flip(budget, account_id, rows)
    a = budget.account(account_id)
    cash = bool(a and a["on_budget"] and a["type"] not in CREDIT_TYPES)
    memory, names = PayeeMemory(budget), CategoryNames(budget)
    income = PayeeMemory(budget, deposits=True)
    out = []
    for r in rows:
        if r.duplicate:
            continue
        amt = -r.amount if invert else r.amount
        cat = None
        if amt > 0 and cash:
            # deposits are income for Ready to Assign, unless this payee's deposits went to a category before
            # (a refund from a store you file under Groceries)
            cat = (r.payee and (income.same_payee(r.payee) or income.similar_payee(r.payee))) or budget.rta_id
        elif r.payee:
            # what you picked for this payee before, then a category named in it, then a similar payee
            cat = memory.same_payee(r.payee) or names.match(r.payee) or memory.similar_payee(r.payee)
        out.append((r, amt, cat))
    return out


def do_import(budget, account_id, rows: list[Row], invert=None) -> int:
    return save_plan(budget, account_id, plan_import(budget, account_id, rows, invert))


def save_plan(budget, account_id, plan) -> int:
    """Write the [(row, amount, category_id)] from plan_import (categories possibly changed by the user)."""
    for r, amt, cat in plan:
        budget.save_transaction(None, account_id, r.date, r.payee, cat, r.memo, amt,
                                cleared="u" if r.pending else "c", import_id=r.import_id, commit=False)
    budget.changed()
    return len(plan)


def export_csv(budget, path: str) -> int:
    path = os.path.expanduser(path)
    splits = budget.splits()
    n = 0
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Account", "Date", "Payee", "Category Group", "Category", "Memo", "Outflow", "Inflow", "Cleared"])
        groups = {c["id"]: (c["group_name"], c["name"]) for c in budget.categories()}
        groups[budget.rta_id] = ("Inflow", "Ready to Assign")
        for t in budget.transactions():
            payee = f"Transfer : {t['transfer_name']}" if t["transfer_account_id"] else t["payee"]
            parts = [(s["category_id"], s["amount"], s["memo"] or t["memo"]) for s in splits.get(t["id"], [])] \
                or [(t["category_id"], t["amount"], t["memo"])]
            for cid, amt, memo in parts:
                g, c = groups.get(cid, ("", ""))
                w.writerow([t["account_name"], t["date"], payee, g, c, memo,
                            f"{-amt / 100:.2f}" if amt < 0 else "", f"{amt / 100:.2f}" if amt > 0 else "",
                            {"u": "Uncleared", "c": "Cleared", "r": "Reconciled"}[t["cleared"]]])
                n += 1
    return n
