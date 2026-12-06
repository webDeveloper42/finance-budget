"""Reports: spending breakdown, income vs expense, net worth."""
from __future__ import annotations

from collections import defaultdict

from ..money import fmt, fmt_short, month_add, month_label, this_month
from .term import clip, ljust, rjust, width

TABS = [("spending", "Spending"), ("income", "Income vs Expense"), ("networth", "Net Worth")]
RANGES = [1, 3, 6, 12]


class ReportsView:
    def report_span(self):
        n = RANGES[self.rep_range]
        return month_add(self.month, -(n - 1)), self.month

    def draw_reports(self, y, x, h, w):
        p = self.p
        cx = x + 1
        for i, (_, label) in enumerate(TABS):
            active = i == self.rep_tab
            s = f" {label} "
            p.put(y, cx, s, "side_sel" if active else "dim")
            cx += width(s) + 1
        first, last = self.report_span()
        n = RANGES[self.rep_range]
        span = month_label(last) if n == 1 else f"{month_label(first, False)} – {month_label(last, False)}"
        s = f"{span}  ·  r: {n} mo"
        p.put(y, x + w - width(s) - 1, s, "dim")
        p.hline(y + 1, x, w)
        body = (y + 3, x + 2, h - 3, w - 4)
        kind = TABS[self.rep_tab][0]
        if kind == "spending":
            self.draw_spending(*body, first, last)
        elif kind == "income":
            self.draw_income(*body, first, last)
        else:
            self.draw_networth(*body, first, last)

    # ── spending ─────────────────────────────────────────────────────────
    def draw_spending(self, y, x, h, w, first, last):
        p, t = self.p, self.t
        spent = self.b.spending(first, last)
        total = sum(spent.values())
        if not total:
            p.put(y, x, "No spending in this period.", "dim")
            return
        cats = {c["id"]: c for c in self.b.categories()}
        by_group = defaultdict(list)
        for cid, v in spent.items():
            c = cats.get(cid)
            by_group[c["group_name"] if c else "(deleted)"].append((v, c["name"] if c else "?"))
        groups = sorted(by_group.items(), key=lambda kv: -sum(v for v, _ in kv[1]))
        n = RANGES[self.rep_range]
        p.put(y, x, "Total spending", "dim")
        p.put(y + 1, x, fmt(total), "title")
        avg = f"{fmt(total // n)} / month avg" if n > 1 else ""
        p.put(y + 1, x + width(fmt(total)) + 3, avg, "dim")
        # stacked share bar across the top
        bw = w
        cx = x
        p.put(y + 3, x, "─" * bw, "bar_empty")
        for gi, (g, items) in enumerate(groups):
            gv = sum(v for v, _ in items)
            seg = max(1, round(bw * gv / total)) if gv else 0
            seg = min(seg, x + bw - cx)
            p.put(y + 3, cx, "█" * seg, self.t.series[gi % len(self.t.series)])
            cx += seg
        lines = []
        for gi, (g, items) in enumerate(groups):
            gv = sum(v for v, _ in items)
            lines.append(("g", gi, g, gv))
            for v, name in sorted(items, reverse=True):
                lines.append(("c", gi, name, v))
        top = self.rep_top = max(0, min(self.rep_top, max(0, len(lines) - (h - 6))))
        name_w = min(28, max(16, w // 4))
        bar_w = w - name_w - 26
        maxv = max(v for kind, _, _, v in lines if kind == "c")
        for i, (kind, gi, name, v) in enumerate(lines[top: top + h - 6]):
            ry = y + 5 + i
            col = self.t.series[gi % len(self.t.series)]
            if kind == "g":
                p.put(ry, x, "■ ", col)
                p.put(ry, x + 2, ljust(name, name_w - 2), "group")
                p.put(ry, x + name_w + bar_w + 2, rjust(fmt(v), 13), "group_amt")
                p.put(ry, x + name_w + bar_w + 16, rjust(f"{100 * v / total:.1f}%", 7), "dim")
            else:
                p.put(ry, x + 2, ljust(name, name_w - 2), "normal")
                frac = v / maxv if maxv else 0
                full = int(frac * bar_w * 8)
                s = "█" * (full // 8) + (" ▏▎▍▌▋▊▉"[full % 8] if full % 8 else "")
                p.put(ry, x + name_w, s, col)
                p.put(ry, x + name_w + bar_w + 2, rjust(fmt(v), 13), "normal")
                p.put(ry, x + name_w + bar_w + 16, rjust(f"{100 * v / total:.1f}%", 7), "dim")

    # ── income vs expense ────────────────────────────────────────────────
    def draw_income(self, y, x, h, w, first, last):
        p = self.p
        n = max(RANGES[self.rep_range], 6)
        rows = self.b.income_expense(month_add(last, -(n - 1)), last)
        tot_i = sum(r[1] for r in rows)
        tot_e = sum(r[2] for r in rows)
        for i, (label, v, a) in enumerate((("Income", tot_i, "pos"), ("Expenses", tot_e, "neg"),
                                            ("Net", tot_i - tot_e, "pos" if tot_i >= tot_e else "neg"))):
            cx = x + i * 22
            p.put(y, cx, label, "dim")
            p.put(y + 1, cx, fmt(v), a)
        p.put(y + 1, x + 66, f"over {n} months", "dim") if w > 85 else None
        mx = max([max(r[1], r[2]) for r in rows] + [1])
        bar_w = max(10, w - 10 - 14 * 3 - 4)
        hy = y + 3
        p.put(hy, x, ljust("MONTH", 10), "side_head")
        p.put(hy, x + 10, ljust("", bar_w), "side_head")
        p.put(hy, x + 10 + bar_w + 1, rjust("INCOME", 13) + " " + rjust("EXPENSES", 13) + " " + rjust("NET", 13), "side_head")
        for i, (m, inc, exp) in enumerate(rows):
            ry = hy + 1 + i * 2
            if ry + 1 >= y + h:
                break
            p.put(ry, x, month_label(m, False), "accent" if m == this_month() else "normal")
            self.p.bar(ry, x + 10, bar_w, inc / mx, "bar_fill", "faint")
            self.p.bar(ry + 1, x + 10, bar_w, max(0, exp) / mx, "bar_neg", "faint")
            p.put(ry, x + 10 + bar_w + 1, rjust(fmt(inc), 13), "pos")
            p.put(ry + 1, x + 10 + bar_w + 15, rjust(fmt(exp), 13), "neg")
            net = inc - exp
            p.put(ry, x + 10 + bar_w + 29, rjust(fmt(net), 13), "pos" if net >= 0 else "neg")

    # ── net worth ────────────────────────────────────────────────────────
    def draw_networth(self, y, x, h, w, first, last):
        p = self.p
        n = max(RANGES[self.rep_range], 12)
        rows = self.b.net_worth(month_add(last, -(n - 1)), last)
        if not rows:
            p.put(y, x, "No accounts yet.", "dim")
            return
        nw = [a + d for _, a, d in rows]
        cur = rows[-1]
        for i, (label, v, a) in enumerate((("Net Worth", nw[-1], "title"), ("Assets", cur[1], "pos"),
                                            ("Debts", cur[2], "neg"))):
            p.put(y, x + i * 22, label, "dim")
            p.put(y + 1, x + i * 22, fmt(v), a)
        if len(nw) > 1:
            ch = nw[-1] - nw[0]
            s = f"{'▲' if ch >= 0 else '▼'} {fmt(abs(ch))} over {len(nw)} months"
            p.put(y + 1, x + 66, s, "pos" if ch >= 0 else "neg") if w > 100 else None
        # vertical bar chart
        ch_h = max(5, h - 6)
        cy0 = y + 3
        lo, hi = min(0, min(nw)), max(0, max(nw))
        rng = (hi - lo) or 1
        axis_w = 9
        col_w = max(3, min(8, (w - axis_w - 2) // len(rows)))
        bar_w = max(1, col_w - 2)
        zero_row = (ch_h - 1) * (hi / rng)  # rows from top where 0 sits

        def row_of(v):
            return (ch_h - 1) * ((hi - v) / rng)

        for r in range(ch_h):
            v = hi - rng * r / max(1, ch_h - 1)
            if r % max(1, ch_h // 4) == 0 or r == ch_h - 1:
                p.put(cy0 + r, x, rjust(fmt_short(int(v)), axis_w - 1), "faint")
                p.put(cy0 + r, x + axis_w, "┤", "faint")
            else:
                p.put(cy0 + r, x + axis_w, "│", "faint")
        for i, ((m, _, _), v) in enumerate(zip(rows, nw)):
            cx = x + axis_w + 2 + i * col_w
            top = row_of(max(v, 0))
            bot = row_of(min(v, 0))
            if v == 0:
                p.put(cy0 + round(zero_row), cx, "▁" * bar_w, "faint")
            for r in range(ch_h if v else 0):
                # partial fill at the top edge for positive bars
                if v >= 0 and top <= r + 1 and r <= zero_row:
                    frac = min(1.0, r + 1 - top)
                    if frac <= 0:
                        continue
                    chs = " ▁▂▃▄▅▆▇█"[max(1, int(frac * 8))]
                    p.put(cy0 + r, cx, chs * bar_w, "bar_acc" if i == len(rows) - 1 else "bar_fill")
                elif v < 0 and zero_row <= r <= bot:
                    p.put(cy0 + r, cx, "█" * bar_w, "bar_neg")
            p.put(cy0 + ch_h, cx, clip(month_label(m, False)[:3], col_w), "dim")
