import datetime as dt
import io
import json
import os
import tempfile
import unittest
from unittest import mock
from contextlib import redirect_stdout

from finance_budget.advisor import llm, systems, ui
from finance_budget.advisor.app import NOTES_MAX, expand_mentions, read_notes
from finance_budget.advisor.tools import GoalStore, Tools, date_hints, fact_hints, safe_eval, snapshot, with_hints
from finance_budget.model import Budget
from finance_budget.money import this_month


class HintTests(unittest.TestCase):
    TODAY = dt.date(2026, 10, 22)

    def test_relative_months(self):
        self.assertIn("last month = 2026-09", date_hints("where did my money go last month", self.TODAY))
        self.assertIn("2026-07 to 2026-09", date_hints("dining over the last 3 months", self.TODAY))

    def test_bare_month_names(self):
        self.assertIn("September = 2026-09", date_hints("groceries in september", self.TODAY))
        self.assertIn("December = 2025-12", date_hints("what did I spend in december", self.TODAY))
        self.assertIn("June = 2027-06", date_hints("save $5k by june", self.TODAY))
        self.assertIn("January = 2026-01", date_hints("spent in Jan 2026?", self.TODAY))

    def test_no_false_hints(self):
        self.assertEqual(date_hints("I may buy a car", self.TODAY), "I may buy a car")

    def test_facts(self):
        snap = "Ready to Assign (x): $5.00\nEMERGENCY FUND: $10\nOther: 1"
        self.assertEqual(fact_hints("is my emergency fund ok?", snap), ["EMERGENCY FUND: $10"])
        self.assertEqual(fact_hints("hello", snap), [])


class CalcTests(unittest.TestCase):
    def test_math(self):
        self.assertEqual(safe_eval("(5000 - 1200) / 8"), 475)
        self.assertEqual(safe_eval("$1,200 * 12"), 14400)
        self.assertAlmostEqual(safe_eval("20% * 50"), 10)
        self.assertEqual(safe_eval("round(10/3, 2)"), 3.33)

    def test_rejects_code(self):
        for bad in ["__import__('os')", "open('x')", "().__class__", "9**9**9"]:
            with self.assertRaises(ValueError):
                safe_eval(bad)


class ToolTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.b = Budget(os.path.join(d, "b.db"))
        g = self.b.add_group("Needs")
        self.food = self.b.add_category(g, "Groceries")
        w = self.b.add_group("Wants")
        self.fun = self.b.add_category(w, "Dining Out")
        self.ef = self.b.add_category(self.b.add_group("Savings"), "Emergency Fund")
        today = dt.date.today()
        self.acct = self.b.add_account("Checking", "checking", 300000, today.replace(day=1))
        self.b.save_transaction(None, self.acct, today, "Kroger #123", self.food, "", -5025)
        self.b.save_transaction(None, self.acct, today, "Taco Bell", self.fun, "weekend", -1299)
        self.b.set_assigned(this_month(), self.ef, 100000)
        self.goals = GoalStore(os.path.join(d, "penny.db"))
        self.t = Tools(self.b, self.goals)

    PLAN = [{"target_cents": 50000, "category_id": 0, "category": "Small", "assigned_cents": 40000, "done": 0},
            {"target_cents": 200000, "category_id": 0, "category": "Big", "assigned_cents": 0, "done": 0},
            {"target_cents": 500, "category_id": 0, "category": "Finished", "assigned_cents": 500, "done": 1}]

    def _main_budget(self, **plan):
        return (mock.patch("finance_budget.advisor.tools.shutil.which", return_value="/bin/hub"),
                mock.patch("finance_budget.advisor.tools.default_path", return_value=self.b.path),
                mock.patch("finance_budget.advisor.tools.hub_plan", **plan))

    def test_todo_targets_never_shown_on_other_budgets(self):
        with mock.patch("finance_budget.advisor.tools.shutil.which", return_value="/bin/hub"), \
                mock.patch("finance_budget.advisor.tools.hub_plan", return_value=self.PLAN) as plan:
            self.assertNotIn("TODO TARGETS", snapshot(self.b, self.goals))
        plan.assert_not_called()

    def test_todo_targets_sorted_with_done_skipped(self):
        plan = [dict(r, category_id=self.ef) for r in self.PLAN]
        a, b, c = self._main_budget(return_value=plan)
        with a, b, c:
            line = next(l for l in snapshot(self.b, self.goals).splitlines() if l.startswith("TODO TARGETS"))
        self.assertLess(line.index("Big:"), line.index("Small:"))
        self.assertNotIn("Finished", line)
        self.assertIn("Big: target $2,000.00, assigned $0.00, available $1,000.00, still to assign $2,000.00", line)

    def test_snapshot_survives_hub_failure(self):
        a, b, c = self._main_budget(side_effect=RuntimeError("boom"))
        with a, b, c:
            self.assertNotIn("TODO TARGETS", snapshot(self.b, self.goals))

    def test_todo_question_gets_targets_beside_it(self):
        snap = "Ready to Assign: $0.00\nTODO TARGETS (x): Big: target $1.00"
        text, direct = with_hints("Which target on my todo list has the most still to assign?", snap)
        self.assertIn("Big: target $1.00", text)
        self.assertTrue(direct)
        self.assertNotIn("TODO TARGETS", with_hints("What did I spend on food?", snap)[0])

    def test_snapshot(self):
        s = snapshot(self.b, self.goals)
        self.assertIn("Ready to Assign", s)
        self.assertIn("Groceries: $0.00 / $50.25", s)
        self.assertIn("EMERGENCY FUND: $1,000.00", s)
        self.assertIn(dt.date.today().isoformat(), s)

    def test_find_transactions(self):
        data, summary = self.t.call("find_transactions", {"text": "kroger"})
        self.assertEqual(data["matches"], 1)
        self.assertEqual(data["total"], "-$50.25")
        # guessed filters that exclude everything get relaxed for a payee search
        data, summary = self.t.call("find_transactions", {"text": "taco", "category": "Groceries"})
        self.assertEqual(data["matches"], 1)
        self.assertIn("relaxed", summary)

    def test_spending(self):
        data, _ = self.t.call("spending_by_category", {"first_month": this_month()})
        self.assertEqual(data["total_spent"], "$63.24")
        self.assertEqual(data["categories"][0]["category"], "Groceries")

    def test_bad_arguments_are_explained(self):
        data, _ = self.t.call("time_to_goal", {"amount_per_month": 200})
        self.assertIn("balance", data["error"])
        self.assertIn("expected", data)
        data, _ = self.t.call("get_month", {"month": "nope"})
        self.assertIn("error", data)
        data, _ = self.t.call("no_such_tool", {})
        self.assertIn("error", data)

    def test_aliases_and_extra_keys(self):
        data, _ = self.t.call("time_to_goal", {"amount": 3200, "per_month": 200, "apr": 24, "junk": 1})
        self.assertEqual(data["months"], 20)
        self.assertAlmostEqual(data["total_interest"], 695.56, places=2)

    def test_goal_plan(self):
        end = dt.date.today().replace(day=1) + dt.timedelta(days=31 * 10)
        data, _ = self.t.call("goal_plan", {"goal_amount": 1000, "deadline": end.strftime("%Y-%m")})
        self.assertEqual(data["months_left"], 10)
        self.assertEqual(data["per_month"], 100.0)

    def test_goals_persist(self):
        self.t.call("remember_goal", {"goal": "Car fund", "target": 5000, "by_date": "2027-06"})
        again = GoalStore(self.goals.path)
        self.assertEqual(again.lines(), ["#1 Car fund (target $5,000.00 by 2027-06)"])
        self.t.call("forget_goal", {"id": 1})
        self.assertEqual(GoalStore(self.goals.path).items, [])

    def test_goals_import_old_json(self):
        d = os.path.dirname(self.goals.path)
        old = os.path.join(d, "penny-goals-old.json")
        with open(old, "w") as f:
            json.dump({"goals": [{"id": 4, "goal": "Trip", "added": "2026-01-01", "target": 800.0}]}, f)
        g = GoalStore(os.path.join(d, "imported.db"), legacy_json=old)
        self.assertEqual(g.lines(), ["#4 Trip (target $800.00)"])
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(old + ".migrated"))

    def test_budget_system(self):
        self.assertEqual(self.goals.system["key"], "zero-based")
        self.assertEqual(systems.reminder(self.goals.system), "")
        self.assertEqual(systems.find("50/30/20"), "50-30-20")
        self.assertEqual(systems.find("Dave Ramsey"), "baby-steps")
        data, _ = self.t.call("set_budget_system", {"system": "50/30/20 rule"})
        self.assertEqual(data["now_using"], "50/30/20 rule")
        again = GoalStore(self.goals.path).system
        self.assertEqual(again["key"], "50-30-20")
        p = systems.prompt(again, self.b, 400000)
        self.assertIn("Needs $2,000.00, Wants $1,200.00, Savings & debt payoff $800.00", p)
        self.assertIn("this system wins", p)
        self.assertIn("50/30/20", systems.reminder(again))

    def test_custom_and_app_plan_systems(self):
        data, _ = self.t.call("set_budget_system", {"system": "my way"})
        self.assertIn("error", data)
        self.t.call("set_budget_system", {"system": "custom", "rules": "no credit cards", "name": "Cash only"})
        self.assertEqual(systems.name(self.goals.system), "Custom: Cash only")
        self.assertIn("Rules: no credit cards", systems.prompt(self.goals.system, self.b))
        self.b.set("plan_70_20_10", json.dumps({"buckets": [["Living", 60], ["Saving", 30], ["Giving", 10]]}))
        self.goals.set_system("70-20-10")
        self.assertIn("Living 60%, Saving 30%", systems.prompt(self.goals.system, self.b))

    def test_chat_log(self):
        self.goals.log("user", "hi")
        self.goals.log("assistant", "hello")
        self.assertEqual([m["content"] for m in GoalStore(self.goals.path).recent_chat()], ["hi", "hello"])
        self.goals.set_system("envelope")       # old advice predates the new system
        self.assertEqual(self.goals.system["since_chat"], 2)


class NotesFileTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.notes = os.path.join(self.dir.name, "my-rules.md")
        with open(self.notes, "w") as f:
            f.write("  60% bills, 25% savings, 15% fun\nno credit cards\n")

    def tearDown(self):
        self.dir.cleanup()

    def test_read_notes(self):
        self.assertEqual(read_notes(self.notes), ("60% bills, 25% savings, 15% fun\nno credit cards", ""))
        self.assertEqual(read_notes(f"'{self.notes}'")[0][:3], "60%")      # quoted paths from drag-and-drop
        with self.assertRaisesRegex(ValueError, "No file"):
            read_notes(os.path.join(self.dir.name, "missing.txt"))
        with self.assertRaisesRegex(ValueError, "folder"):
            read_notes(self.dir.name)

    def test_long_and_empty_notes(self):
        with open(self.notes, "w") as f:
            f.write("x" * (NOTES_MAX + 50))
        text, note = read_notes(self.notes)
        self.assertEqual(len(text), NOTES_MAX)
        self.assertIn("first", note)
        open(self.notes, "w").close()
        with self.assertRaisesRegex(ValueError, "empty"):
            read_notes(self.notes)

    def test_mentions(self):
        msg, attached = expand_mentions(f"set my system from @{self.notes}. email me@home")
        self.assertEqual(attached, [self.notes])
        self.assertIn("no credit cards", msg)
        self.assertIn("email me@home", msg)
        self.assertEqual(expand_mentions("ping @nobody"), ("ping @nobody", []))


class LeakedCallTests(unittest.TestCase):
    def test_json_in_text(self):
        text, calls = llm._calls_in_text('{"name": "calculate", "arguments": {"expression": "1+1"}}', {"calculate"})
        self.assertEqual(text, "")
        self.assertEqual(calls[0]["function"]["name"], "calculate")
        text, calls = llm._calls_in_text("Just {some} text", {"calculate"})
        self.assertEqual((text, calls), ("Just {some} text", []))


class MarkdownTests(unittest.TestCase):
    def render(self, chunks):
        buf = io.StringIO()
        with redirect_stdout(buf):
            md = ui.Markdown()
            md.width = 40
            for c in chunks:
                md.feed(c)
            md.finish()
        return ui.ANSI.sub("", buf.getvalue())

    def test_streamed_words_wrap_with_bullet(self):
        text = "You spent **$555.25** on groceries in September, which is about a fifth of everything."
        out = self.render([text[i:i + 3] for i in range(0, len(text), 3)])
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("⏺ You spent $555.25"))
        self.assertTrue(all(len(ln) <= 40 for ln in lines))
        self.assertTrue(all(ln.startswith("  ") for ln in lines[1:]))

    def test_lists_and_headings(self):
        out = self.render(["## Plan\n- Cut dining\n1. Move `m` money\n"])
        self.assertEqual(out.splitlines(), ["⏺ Plan", "  • Cut dining", "  1. Move m money"])


if __name__ == "__main__":
    unittest.main()
