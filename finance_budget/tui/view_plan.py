"""70/20/10 plan: a purely visual split of monthly income. Nothing here touches the budget."""
from __future__ import annotations

import json

from ..money import fmt, month_add, month_label, parse_amount, this_month
from .term import ljust, rjust, width
from .widgets import Field, Form

DEFAULT_PLAN = [["Living expenses", 70], ["Savings & investing", 20], ["Debt / giving", 10]]
PLAN_HINTS = {
    0: "rent, groceries, bills, transport, fun money",
    1: "emergency fund, retirement, long-term goals",
    2: "extra debt payments, charity, tithing",
}


class PlanView:
    # ── state (stored in meta, outside the budget math) ─────────────────
    def plan_load(self):
        try:
            d = json.loads(self.b.get("plan_70_20_10", "") or "{}")
        except ValueError:
            d = {}
        buckets = d.get("buckets") or [list(b) for b in DEFAULT_PLAN]
        return buckets, d.get("income")

    def plan_save(self, buckets, income):
        self.b.set("plan_70_20_10", json.dumps({"buckets": buckets, "income": income}))

    def plan_income(self, income):
        """Planned income: a fixed amount if one was set, else what came in this month."""
        if income is not None:
            return income, "planned income"
        rows = self.b.income_expense(self.month, self.month)
        return (rows[-1][1] if rows else 0), f"income in {month_label(self.month)}"

    # ── drawing ──────────────────────────────────────────────────────────
    def draw_plan(self, y, x, h, w):
        p = self.p
        buckets, fixed = self.plan_load()
        self.plan_sel = max(0, min(self.plan_sel, len(buckets) - 1))
        income, basis = self.plan_income(fixed)
        total = sum(pct for _, pct in buckets)
        x, w = x + 2, w - 4

        p.put(y, x, "70 / 20 / 10 PLAN", "side_head")
        note = "a visual plan only: it doesn't change your budget"
        if w > width(note) + 22:
            p.put(y, x + w - width(note), note, "faint")
        p.put(y + 2, x, basis.capitalize(), "dim")
        p.put(y + 3, x, fmt(income), "title")
        if fixed is None:
            p.put(y + 3, x + width(fmt(income)) + 3, "i: set a fixed amount", "faint")
        else:
            p.put(y + 3, x + width(fmt(income)) + 3, "i: change · I: use actual income", "faint")
        split = " / ".join(str(pct) for _, pct in buckets)
        ok = total == 100
        tag = f"{split}  =  {total}%"
        p.put(y + 2, x + w - width(tag), tag, "pos" if ok else "warn")
        if not ok:
            msg = f"{100 - total}% left to plan" if total < 100 else f"{total - 100}% over 100"
            p.put(y + 3, x + w - width(msg), msg, "warn")

        # stacked bar showing the whole split
        by = y + 5
        p.put(by, x, "─" * w, "bar_empty")
        cx = x
        scale = max(100, total)
        for i, (_, pct) in enumerate(buckets):
            seg = min(round(w * pct / scale), x + w - cx)
            if seg > 0:
                p.put(by, cx, "█" * seg, self.t.series[i % len(self.t.series)])
                cx += seg

        # one block per bucket
        bar_w = max(10, w - 44)
        ry = by + 2
        for i, (name, pct) in enumerate(buckets):
            if ry + 2 >= y + h:
                break
            sel = i == self.plan_sel
            col = self.t.series[i % len(self.t.series)]
            p.put(ry, x - 2, "▌" if sel else " ", "accent_b")
            p.put(ry, x, "■ ", col)
            p.put(ry, x + 2, ljust(name, 24), "title" if sel else "group")
            adj = f"‹ {pct:>3}% ›" if sel else f"  {pct:>3}%  "
            p.put(ry, x + 27, adj, "accent_b" if sel else "normal")
            p.put(ry, x + w - 14, rjust(fmt(income * pct // 100), 14), "title" if sel else "normal")
            p.bar(ry + 1, x + 2, bar_w, pct / 100, col, "faint")
            hint = PLAN_HINTS.get(i, "")
            if hint and w - bar_w - 6 > 20:
                p.put(ry + 1, x + bar_w + 4, hint[: w - bar_w - 6], "faint")
            ry += 3

        if ry < y + h:
            left = income - sum(income * pct // 100 for _, pct in buckets)
            if left and not ok:
                s = f"Unplanned: {fmt(left)}" if left > 0 else f"Over-planned: {fmt(-left)}"
                p.put(ry, x + 2, s, "warn")

    # ── keys ─────────────────────────────────────────────────────────────
    def handle_plan(self, k):
        buckets, fixed = self.plan_load()
        i = self.plan_sel = max(0, min(self.plan_sel, len(buckets) - 1))

        def bump(d):
            buckets[i][1] = max(0, min(100, buckets[i][1] + d))
            self.plan_save(buckets, fixed)

        if k in ("down", "j"):
            self.plan_sel = min(len(buckets) - 1, i + 1)
        elif k in ("up", "k"):
            self.plan_sel = max(0, i - 1)
        elif k in ("right", "l", "+", "="):
            bump(1)
        elif k in ("left", "h", "-"):
            bump(-1)
        elif k == ">":
            bump(5)
        elif k == "<":
            bump(-5)
        elif k in ("enter", "e"):
            self.dlg_plan_bucket(buckets, fixed, i)
        elif k == "i":
            self.dlg_plan_income(buckets, fixed)
        elif k == "I":
            self.plan_save(buckets, None)
            self.notify("Using each month's actual income")
        elif k == "0":
            self.plan_save([list(b) for b in DEFAULT_PLAN], fixed)
            self.notify("Reset to 70 / 20 / 10")
        elif k == "[":
            self.set_month(month_add(self.month, -1))
        elif k == "]":
            self.set_month(month_add(self.month, 1))
        elif k == ".":
            self.set_month(this_month())

    def dlg_plan_bucket(self, buckets, fixed, i):
        def submit(f, app):
            try:
                pct = int(float(f["pct"].text.strip().rstrip("%")))
            except ValueError:
                return "Enter a whole percentage, like 70"
            if not 0 <= pct <= 100:
                return "Percentage must be between 0 and 100"
            buckets[i] = [f["name"].text.strip() or buckets[i][0], pct]
            self.plan_save(buckets, fixed)
            return None

        self.push(Form("Edit plan bucket", [
            Field("name", "Name", value=buckets[i][0]),
            Field("pct", "Percent", value=str(buckets[i][1]), hint="0–100; the three should add up to 100"),
        ], submit, width=56))

    def dlg_plan_income(self, buckets, fixed):
        def submit(f, app):
            text = f["amt"].text.strip()
            self.plan_save(buckets, parse_amount(text) if text else None)
            return None

        self.push(Form("Planned monthly income", [
            Field("amt", "Amount", value=fmt(fixed, symbol="") if fixed is not None else "",
                  placeholder="blank = use actual income", hint="e.g. 4200 or 2100*2"),
        ], submit, width=56))
