import datetime as dt
import os
import tempfile
import unittest

from finance_budget.model import Budget
from finance_budget.money import parse_amount, parse_date, fmt, month_add


class MoneyTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_amount("12.50"), 1250)
        self.assertEqual(parse_amount("$1,200"), 120000)
        self.assertEqual(parse_amount("10+2.5*2"), 1500)
        self.assertEqual(parse_amount("100/3"), 3333)
        self.assertEqual(parse_amount(""), 0)
        with self.assertRaises(ValueError):
            parse_amount("abc+")

    def test_fmt(self):
        self.assertEqual(fmt(-123456), "-$1,234.56")
        self.assertEqual(fmt(5), "$0.05")

    def test_dates(self):
        self.assertEqual(parse_date("2026-02-03"), dt.date(2026, 2, 3))
        self.assertEqual(parse_date("2/3/26"), dt.date(2026, 2, 3))
        self.assertEqual(month_add("2026-01", -1), "2025-12")


class EngineTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(self.path)
        self.b = Budget(self.path)
        g = self.b.add_group("Needs")
        self.food = self.b.add_category(g, "Food")
        self.rent = self.b.add_category(g, "Rent")
        self.m1 = "2026-01"
        self.m2 = "2026-02"
        self.chk = self.b.add_account("Checking", "checking", 100000, dt.date(2026, 1, 1))

    def tearDown(self):
        self.b.close()
        os.unlink(self.path)

    def spend(self, acct, cat, amount, date):
        return self.b.save_transaction(None, acct, date, "Shop", cat, "", -amount)

    def test_rta_and_rollover(self):
        b = self.b
        self.assertEqual(b.rta(self.m1)[0], 100000)
        b.set_assigned(self.m1, self.food, 30000)
        self.spend(self.chk, self.food, 10000, "2026-01-10")
        v = b.month_view(self.m1)
        self.assertEqual(v.rta, 70000)
        self.assertEqual(v.by_id[self.food].m.available, 20000)
        v2 = b.month_view(self.m2)
        self.assertEqual(v2.by_id[self.food].m.carry, 20000)
        self.assertEqual(v2.rta, 70000)

    def test_cash_overspending_hits_next_month(self):
        b = self.b
        b.set_assigned(self.m1, self.food, 5000)
        self.spend(self.chk, self.food, 8000, "2026-01-10")
        v = b.month_view(self.m1)
        self.assertEqual(v.by_id[self.food].m.cash_over, 3000)
        self.assertEqual(v.rta, 95000)  # not yet deducted
        v2 = b.month_view(self.m2)
        self.assertEqual(v2.by_id[self.food].m.carry, 0)
        self.assertEqual(v2.rta, 92000)

    def test_credit_card_payment_category(self):
        b = self.b
        visa = b.add_account("Visa", "credit", 0, dt.date(2026, 1, 1))
        cc = b.q1("SELECT id FROM categories WHERE cc_account_id=?", (visa,))["id"]
        b.set_assigned(self.m1, self.food, 5000)
        self.spend(visa, self.food, 8000, "2026-01-10")
        v = b.month_view(self.m1)
        # $50 was funded -> moves to payment; $30 is credit overspending
        self.assertEqual(v.by_id[cc].m.available, 5000)
        self.assertEqual(v.by_id[self.food].m.credit_over, 3000)
        v2 = b.month_view(self.m2)
        self.assertEqual(v2.rta, 95000)  # credit overspending doesn't touch RTA
        # pay the card $50 from checking
        b.save_transaction(None, self.chk, "2026-02-02", "", None, "", -5000, transfer_account_id=visa)
        v2 = b.month_view(self.m2)
        self.assertEqual(v2.by_id[cc].m.available, 0)
        self.assertEqual(v2.rta, 95000)
        self.assertEqual(b.account(visa)["balance"], -3000)

    def test_transfer_pairs_and_delete(self):
        b = self.b
        sav = b.add_account("Savings", "savings", 0, dt.date(2026, 1, 1))
        t = b.save_transaction(None, self.chk, "2026-01-05", "", None, "", -20000, transfer_account_id=sav)
        self.assertEqual(b.account(sav)["balance"], 20000)
        b.save_transaction(t, self.chk, "2026-01-05", "", None, "", -25000, transfer_account_id=sav)
        self.assertEqual(b.account(sav)["balance"], 25000)
        self.assertEqual(b.rta(self.m1)[0], 100000)
        b.delete_transaction(t)
        self.assertEqual(b.account(sav)["balance"], 0)

    def test_splits(self):
        b = self.b
        b.save_transaction(None, self.chk, "2026-01-05", "Store", None, "", -9000,
                           splits=[(self.food, -6000, ""), (self.rent, -3000, "")])
        v = b.month_view(self.m1)
        self.assertEqual(v.by_id[self.food].m.activity, -6000)
        self.assertEqual(v.by_id[self.rent].m.activity, -3000)

    def test_goal_underfunded(self):
        b = self.b
        b.set_goal(self.rent, "monthly", 120000)
        b.set_assigned(self.m1, self.rent, 50000)
        g = b.month_view(self.m1).by_id[self.rent].goal
        self.assertEqual(g.underfunded, 70000)
        b.set_goal(self.food, "by_date", 60000, "2026-06-01")
        g = b.month_view(self.m1).by_id[self.food].goal
        self.assertEqual(g.needed, 10000)

    def test_goal_income_pct(self):
        b = self.b
        b.set_goal(self.food, "income_pct", 2500, payee="Stripe")
        b.save_transaction(None, self.chk, "2026-01-09", "STRIPE DES:TRANSFER", b.rta_id, "", 40000)
        b.save_transaction(None, self.chk, "2026-01-12", "Payroll", b.rta_id, "", 100000)
        b.save_transaction(None, self.chk, "2026-02-02", "Stripe", b.rta_id, "", 20000)
        # each matching deposit has its percent assigned the moment it's recorded
        self.assertEqual(b.assigned(self.m1, self.food), 10000)
        self.assertEqual(b.assigned(self.m2, self.food), 5000)
        g = b.month_view(self.m1).by_id[self.food].goal
        self.assertEqual((g.needed, g.underfunded), (10000, 0))
        self.assertEqual(b.month_view(self.m1).rta, 100000 + 40000 + 100000 - 10000 - 5000)
        # editing an existing deposit doesn't take the percent a second time
        tid = b.save_transaction(None, self.chk, "2026-01-20", "Stripe", b.rta_id, "", 10000)
        b.save_transaction(tid, self.chk, "2026-01-20", "Stripe", b.rta_id, "", 10000)
        self.assertEqual(b.assigned(self.m1, self.food), 12500)

    def test_undo_redo(self):
        b = self.b
        b.checkpoint("assign")
        b.set_assigned(self.m1, self.food, 1000)
        self.assertEqual(b.undo(), "assign")
        self.assertEqual(b.assigned(self.m1, self.food), 0)
        b.redo()
        self.assertEqual(b.assigned(self.m1, self.food), 1000)

    def test_reconcile_adjustment(self):
        b = self.b
        diff = b.reconcile(self.chk, 99000)
        self.assertEqual(diff, -1000)
        self.assertEqual(b.account(self.chk)["balance"], 99000)
        from finance_budget.money import this_month
        self.assertEqual(b.rta(this_month())[0], 99000)

    def test_scheduled(self):
        b = self.b
        b.save_scheduled(None, self.chk, "2026-01-15", "monthly", "Landlord", self.rent, "", -50000)
        n = b.process_scheduled(dt.date(2026, 3, 20))
        self.assertEqual(n, 3)
        self.assertEqual(b.scheduled()[0]["next_date"], "2026-04-15")

    def test_age_of_money(self):
        b = self.b
        self.spend(self.chk, self.food, 1000, "2026-01-31")
        self.assertEqual(b.age_of_money(), 30)

    def test_undo_keeps_view_preferences(self):
        b = self.b
        b.checkpoint("assign")
        b.set_assigned(self.m1, self.food, 5000)
        b.set("collapsed", "[1]")
        b.undo()
        self.assertEqual(b.assigned(self.m1, self.food), 0)
        self.assertEqual(b.get("collapsed"), "[1]")
        b.redo()
        self.assertEqual(b.assigned(self.m1, self.food), 5000)
        self.assertEqual(b.get("collapsed"), "[1]")

    def test_daily_backup(self):
        b = self.b
        d = os.path.join(os.path.dirname(self.path), "backups")
        stem = os.path.splitext(os.path.basename(self.path))[0]
        os.makedirs(d, exist_ok=True)
        for day in range(1, 4):
            open(os.path.join(d, f"{stem}-2020-01-0{day}.db"), "w").close()
        dest = b.daily_backup(keep=2)
        self.assertTrue(dest and os.path.exists(dest))
        self.assertEqual(os.stat(dest).st_mode & 0o777, 0o600)   # private, like the budget
        self.assertIsNone(b.daily_backup(keep=2))  # once a day
        kept = sorted(f for f in os.listdir(d) if f.startswith(stem + "-"))
        self.assertEqual(kept, [f"{stem}-2020-01-03.db", os.path.basename(dest)])
        copy = Budget(dest)
        self.assertEqual(copy.account(self.chk)["balance"], b.account(self.chk)["balance"])
        copy.close()
        for f in os.listdir(d):
            os.remove(os.path.join(d, f))
        os.rmdir(d)


class OtherProgramTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "b.db")
        self.a = Budget(self.path)
        self.addCleanup(self.a.close)
        self.acct = self.a.add_account("Checking", "checking", 100000)
        self.gid = self.a.add_group("G")
        self.cat = self.a.add_category(self.gid, "C")
        self.a.sync()

    def test_undo_cant_erase_another_programs_save(self):
        self.a.checkpoint("assign")
        self.a.set_assigned("2026-11", self.cat, 500)
        other = Budget(self.path)
        other.set_assigned("2026-11", self.cat, 900)
        other.close()
        self.assertIsNone(self.a.undo())
        self.assertEqual(self.a.assigned("2026-11", self.cat), 900)

    def test_own_undo_still_works(self):
        self.a.checkpoint("assign")
        self.a.set_assigned("2026-11", self.cat, 500)
        self.assertEqual(self.a.undo(), "assign")
        self.assertEqual(self.a.assigned("2026-11", self.cat), 0)
        self.assertEqual(self.a.redo(), "assign")
        self.assertEqual(self.a.assigned("2026-11", self.cat), 500)

    def test_numbers_refresh_after_another_programs_save(self):
        self.assertEqual(self.a.month_view("2026-11").by_id[self.cat].m.assigned, 0)
        other = Budget(self.path)
        other.set_assigned("2026-11", self.cat, 700)
        other.close()
        self.assertTrue(self.a.sync())
        self.assertEqual(self.a.month_view("2026-11").by_id[self.cat].m.assigned, 700)
        self.assertFalse(self.a.sync())


if __name__ == "__main__":
    unittest.main()
