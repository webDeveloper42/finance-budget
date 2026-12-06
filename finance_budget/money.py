"""Money and date helpers.

All money is stored as integer cents. Amount inputs accept arithmetic
("12.50+3.25", "100/3", "$1,200") the way a calculator would.
"""
from __future__ import annotations

import ast
import calendar
import datetime as dt
import re
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

CURRENCY = "$"


# ── money ────────────────────────────────────────────────────────────────

def fmt(cents: int, symbol: str | None = None, plus: bool = False, blank_zero: bool = False) -> str:
    if blank_zero and not cents:
        return ""
    sym = CURRENCY if symbol is None else symbol
    c = abs(int(cents))
    s = f"{sym}{c // 100:,}.{c % 100:02d}"
    if cents < 0:
        return "-" + s
    if plus and cents > 0:
        return "+" + s
    return s


def fmt_short(cents: int) -> str:
    """Compact money for chart axes: $1.2k, $3.4M."""
    v = abs(cents) / 100
    sign = "-" if cents < 0 else ""
    if v >= 1_000_000:
        return f"{sign}{CURRENCY}{v / 1_000_000:.1f}M"
    if v >= 10_000:
        return f"{sign}{CURRENCY}{v / 1000:.0f}k"
    if v >= 1000:
        return f"{sign}{CURRENCY}{v / 1000:.1f}k"
    return f"{sign}{CURRENCY}{v:.0f}"


_ALLOWED_BIN = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
                ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b}


def _eval(node, src):
    if isinstance(node, ast.Expression):
        return _eval(node.body, src)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return Decimal(ast.get_source_segment(src, node))
    if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BIN:
        return _ALLOWED_BIN[type(node.op)](_eval(node.left, src), _eval(node.right, src))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _eval(node.operand, src)
        return -v if isinstance(node.op, ast.USub) else v
    raise ValueError("invalid amount")


def parse_amount(text: str) -> int:
    """Parse an amount expression into cents. Empty string -> 0."""
    s = text.strip()
    if not s:
        return 0
    s = re.sub(r"[^0-9.+\-*/() ]", "", s.replace(",", ""))
    if not s.strip():
        raise ValueError("invalid amount")
    try:
        value = _eval(ast.parse(s, mode="eval"), s)
    except (SyntaxError, InvalidOperation, ZeroDivisionError, TypeError) as e:
        raise ValueError("invalid amount") from e
    return int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def to_input(cents: int) -> str:
    """Render cents for an editable input box (no symbol, no commas)."""
    if not cents:
        return ""
    sign = "-" if cents < 0 else ""
    c = abs(cents)
    return f"{sign}{c // 100}.{c % 100:02d}"


# ── months ───────────────────────────────────────────────────────────────

def month_of(d: str | dt.date) -> str:
    return d[:7] if isinstance(d, str) else d.strftime("%Y-%m")


def _midx(m: str) -> int:
    return int(m[:4]) * 12 + int(m[5:7]) - 1


def month_add(m: str, n: int) -> str:
    i = _midx(m) + n
    return f"{i // 12:04d}-{i % 12 + 1:02d}"


def month_diff(a: str, b: str) -> int:
    """Number of months from a to b (b - a)."""
    return _midx(b) - _midx(a)


def month_label(m: str, long: bool = True) -> str:
    d = dt.date(int(m[:4]), int(m[5:7]), 1)
    return d.strftime("%B %Y" if long else "%b %Y")


def month_range(a: str, b: str):
    m = a
    while m <= b:
        yield m
        m = month_add(m, 1)


def this_month() -> str:
    return month_of(dt.date.today())


def add_months_to_date(d: dt.date, n: int) -> dt.date:
    i = d.year * 12 + d.month - 1 + n
    y, mo = i // 12, i % 12 + 1
    return dt.date(y, mo, min(d.day, calendar.monthrange(y, mo)[1]))


# ── dates ────────────────────────────────────────────────────────────────

def parse_date(text: str, ref: dt.date | None = None) -> dt.date:
    """Flexible date entry.

    ''/t/today, y/yesterday, +N/-N (days from today), D (day of this month),
    M/D, M/D/YY, M/D/YYYY, YYYY-MM-DD.
    """
    today = dt.date.today()
    ref = ref or today
    s = text.strip().lower()
    if s in ("", "t", "today"):
        return today
    if s in ("y", "yesterday"):
        return today - dt.timedelta(days=1)
    if s in ("tm", "tomorrow"):
        return today + dt.timedelta(days=1)
    if re.fullmatch(r"[+-]\d+", s):
        return today + dt.timedelta(days=int(s))
    if re.fullmatch(r"\d{1,2}", s):
        return ref.replace(day=int(s))
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if m:
        return dt.date(int(m[1]), int(m[2]), int(m[3]))
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?", s)
    if m:
        y = int(m[3]) if m[3] else ref.year
        if y < 100:
            y += 2000
        return dt.date(y, int(m[1]), int(m[2]))
    raise ValueError(f"can't read date '{text}'")
