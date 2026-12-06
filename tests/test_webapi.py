import datetime as dt
import os
import tempfile
import unittest

from finance_budget.model import Budget
from finance_budget.webapi import BudgetApi, BudgetError

M = "2026-11"


class Api(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "b.db")
        b = Budget(self.path)
        self.acct = b.add_account("Checking", "checking", 100000, dt.date.fromisoformat(f"{M}-01"))  # opened in M, whatever today is
        gid = b.add_group("Bills")
        self.gid = gid
        self.rent = b.add_category(gid, "Rent")
        self.food = b.add_category(gid, "Food")
        b.set_goal(self.rent, "monthly", 50000)
        b.close()
        self.api = BudgetApi(self.path)
        self.addCleanup(self.api.close)

    def do(self, action, **data):
        return self.api.do(action, data)

    def cat(self, cid, month=M):
        return next(c for g in self.api.state(month)["groups"] for c in g["cats"] if c["id"] == cid)

    def test_matches_the_engine(self):
        self.do("assign", month=M, cat=self.rent, amount="200+50")
        state = self.api.state(M)
        b = Budget(self.path)
        engine = b.month_view(M)
        self.assertEqual(state["rta"], engine.rta)
        self.assertEqual(self.cat(self.rent)["assigned"], 25000)
        self.assertEqual(self.cat(self.rent)["goal"]["underfunded"], engine.by_id[self.rent].goal.underfunded)
        self.assertEqual(state["summary"]["available"], engine.available_total)
        self.assertEqual(state["accounts"][0]["balance"], 100000)
        b.close()

    def test_move_money(self):
        self.do("assign", month=M, cat=self.food, amount="100")
        self.do("move", month=M, **{"from": self.food, "to": self.rent}, amount="30")
        self.assertEqual((self.cat(self.food)["available"], self.cat(self.rent)["available"]), (7000, 3000))
        self.do("move", month=M, **{"from": None, "to": self.rent}, amount="10")
        self.assertEqual(self.cat(self.rent)["assigned"], 4000)
        for bad in ("0", "-5", "abc"):
            with self.assertRaises(BudgetError):
                self.do("move", month=M, **{"from": self.food, "to": self.rent}, amount=bad)
        with self.assertRaises(BudgetError):
            self.do("move", month=M, **{"from": self.food, "to": self.food}, amount="1")

    def test_auto_assign(self):
        self.do("auto_all", month=M, mode="under")
        self.assertEqual(self.cat(self.rent)["assigned"], 50000)
        self.do("auto_all", month=M, mode="zero")
        self.assertEqual(self.cat(self.rent)["assigned"], 0)
        self.do("auto_one", month=M, cat=self.rent, mode="under")
        self.assertEqual(self.cat(self.rent)["assigned"], 50000)
        with self.assertRaises(BudgetError):
            self.do("auto_all", month=M, mode="delete")

    def test_undo_redo(self):
        self.do("assign", month=M, cat=self.food, amount="5")
        self.assertIn("Food", self.api.state(M)["undo"])
        self.do("undo")
        self.assertEqual(self.cat(self.food)["assigned"], 0)
        self.do("redo")
        self.assertEqual(self.cat(self.food)["assigned"], 500)

    def test_undo_refuses_after_another_program_saves(self):
        self.do("assign", month=M, cat=self.food, amount="5")
        other = Budget(self.path)
        other.set_assigned(M, self.rent, 123)
        other.close()
        with self.assertRaises(BudgetError):
            self.do("undo")
        self.assertEqual(self.cat(self.rent)["assigned"], 123)
        self.assertEqual(self.cat(self.food)["assigned"], 500)

    def txn(self, **over):
        base = dict(account=self.acct, date="2026-11-03", payee="Cava", category=self.food, memo="", outflow="12.50", inflow="")
        return self.do("save_txn", **{**base, **over})["id"]

    def test_transactions(self):
        tid = self.txn()
        row = next(r for r in self.api.register(self.acct)["rows"] if r["id"] == tid)
        self.assertEqual((row["amount"], row["payee"], row["category_name"], row["cleared"]), (-1250, "Cava", "Food", "u"))
        self.assertEqual(self.cat(self.food)["activity"], -1250)
        self.do("set_cleared", id=tid, state="c")
        self.txn(id=tid, outflow="20", payee="Chipotle")
        row = next(r for r in self.api.register()["rows"] if r["id"] == tid)
        self.assertEqual((row["amount"], row["payee"], row["cleared"]), (-2000, "Chipotle", "c"))
        self.do("delete_txn", id=tid)
        self.assertEqual(self.cat(self.food)["activity"], 0)

    def test_inflow_without_category_goes_to_ready_to_assign(self):
        before = self.api.state(M)["rta"]
        self.txn(date=f"{M}-05", category=None, payee="Paycheck", outflow="", inflow="300")
        self.assertEqual(self.api.state(M)["rta"], before + 30000)

    def test_bad_transactions_are_refused(self):
        for over in (dict(outflow="", inflow=""), dict(outflow="1", inflow="2"), dict(outflow="-5"),
                     dict(date="nope"), dict(date="2026-13-01"), dict(account=999), dict(category=999), dict(account="1")):
            with self.assertRaises(BudgetError, msg=over):
                self.txn(**over)
        self.assertEqual(len(self.api.register()["rows"]), 1)  # only the starting balance

    def test_splits(self):
        tid = self.txn(category=None, outflow="30", splits=[dict(category=self.food, outflow="10", memo="a"), dict(category=self.rent, outflow="20")])
        row = next(r for r in self.api.register()["rows"] if r["id"] == tid)
        self.assertEqual((row["category_name"], [x["amount"] for x in row["splits"]]), ("Split", [-1000, -2000]))
        self.assertEqual((self.cat(self.food, "2026-11")["activity"], self.cat(self.rent, "2026-11")["activity"]), (-1000, -2000))
        self.txn(id=tid, outflow="30", memo="kept", splits=[dict(category=self.food, outflow="15"), dict(category=self.rent, outflow="15")])
        row = next(r for r in self.api.register()["rows"] if r["id"] == tid)
        self.assertEqual([x["amount"] for x in row["splits"]], [-1500, -1500])
        for bad in ([dict(category=self.food, outflow="1"), dict(category=self.rent, outflow="1")], [dict(category=self.food, outflow="30")], [dict(category=999, outflow="10"), dict(category=self.rent, outflow="20")], "x"):
            with self.assertRaises(BudgetError, msg=bad):
                self.txn(outflow="30", splits=bad)

    def test_transfers(self):
        savings = self.do("add_account", name="Savings", type="savings", balance="0", date="2026-10-01")["id"]
        tid = self.txn(category=None, payee="", outflow="50", transfer_account=savings)
        rows = self.api.register()["rows"]
        here = next(r for r in rows if r["id"] == tid)
        other = next(r for r in rows if r["account"] == savings and r["amount"] == 5000)
        self.assertEqual((here["payee"], here["transfer_account"]), ("Transfer: Savings", savings))
        self.assertEqual(other["payee"], "Transfer: Checking")
        balances = {a["name"]: a["balance"] for a in self.api.state(M)["accounts"]}
        self.assertEqual((balances["Checking"], balances["Savings"]), (95000, 5000))
        self.txn(id=tid, category=None, payee="", outflow="60", transfer_account=savings)
        self.assertEqual({a["name"]: a["balance"] for a in self.api.state(M)["accounts"]}["Savings"], 6000)
        self.do("delete_txn", id=tid)
        self.assertEqual({a["name"]: a["balance"] for a in self.api.state(M)["accounts"]}["Savings"], 0)
        for bad in (dict(transfer_account=self.acct), dict(transfer_account=999), dict(transfer_account=savings, splits=[dict(outflow="6"), dict(outflow="6")], outflow="12")):
            with self.assertRaises(BudgetError, msg=bad):
                self.txn(**bad)

    def test_starting_balance_can_be_edited_like_the_terminal(self):
        b = Budget(self.path)
        start = b.q1("SELECT id FROM transactions WHERE kind='starting' AND account_id=?", (self.acct,))["id"]
        rta = b.rta_id
        b.close()
        self.txn(id=start, payee="Starting Balance", category=rta, outflow="", inflow="1200")
        row = next(r for r in self.api.register()["rows"] if r["id"] == start)
        self.assertEqual((row["amount"], row["kind"]), (120000, "starting"))

    def test_assign_plus_and_minus_adjust(self):
        self.do("assign", month=M, cat=self.food, amount="100")
        self.do("assign", month=M, cat=self.food, amount="+50")
        self.assertEqual(self.cat(self.food)["assigned"], 15000)
        self.do("assign", month=M, cat=self.food, amount="-20")
        self.assertEqual(self.cat(self.food)["assigned"], 13000)
        self.do("assign", month=M, cat=self.food, amount="10+5")
        self.assertEqual(self.cat(self.food)["assigned"], 1500)

    def test_account_management(self):
        aid = self.do("add_account", name="Old", type="checking", balance="0", date="2026-10-01")["id"]
        self.do("edit_account", id=aid, name="New", note="n")
        self.assertEqual(next(a for a in self.api.state(M)["accounts"] if a["id"] == aid)["note"], "n")
        with self.assertRaises(BudgetError):
            self.do("edit_account", id=aid, name="Checking")
        self.do("close_account", id=aid)
        s = self.api.state(M)
        self.assertNotIn(aid, [a["id"] for a in s["accounts"]])
        self.assertIn(aid, [a["id"] for a in s["closed_accounts"]])
        self.do("close_account", id=aid)
        self.assertIn(aid, [a["id"] for a in self.api.state(M)["accounts"]])
        self.do("delete_account", id=aid)
        self.assertNotIn(aid, [a["id"] for a in self.api.state(M)["accounts"]])
        self.do("undo")
        self.assertIn(aid, [a["id"] for a in self.api.state(M)["accounts"]])

    def test_reconcile(self):
        self.txn(outflow="10")
        out = self.do("reconcile", id=self.acct, balance="995")
        self.assertEqual(out["difference"], -500)
        a = next(a for a in self.api.state(M)["accounts"] if a["id"] == self.acct)
        self.assertEqual(a["cleared"], 99500)
        self.assertTrue(a["reconciled"])
        kinds = {r["kind"] for r in self.api.register(self.acct)["rows"]}
        self.assertIn("adjust", kinds)
        self.do("undo")
        card = self.do("add_account", name="Visa", type="credit", balance="50", date="2026-10-01")["id"]
        self.assertEqual(self.do("reconcile", id=card, balance="50")["difference"], 0)
        self.assertIn("difference", self.do("reconcile", id=card, balance="20", owed=False))

    def test_category_and_group_management(self):
        c, g2 = self.food, self.do("add_group", name="Fun")["id"]
        self.do("rename_category", cat=c, name="Groceries")
        self.do("category_note", cat=c, note="weekly shop")
        self.assertEqual((self.cat(c)["name"], self.cat(c)["note"]), ("Groceries", "weekly shop"))
        order = lambda: [x["name"] for g in self.api.state(M)["groups"] if g["id"] == self.gid for x in g["cats"]]
        before = order()
        self.do("move_category", cat=c, step=-1)
        self.assertNotEqual(order(), before)
        self.do("move_category", cat=c, group=g2)
        self.assertEqual(self.cat(c)["group_id"], g2)
        self.do("hide_category", cat=c)
        self.assertNotIn(c, [x["id"] for g in self.api.state(M)["groups"] for x in g["cats"]])
        self.assertIn(c, [x["id"] for g in self.api.state(M, True)["groups"] for x in g["cats"]])
        self.do("hide_category", cat=c)
        self.do("rename_group", group=g2, name="Play")
        ids = lambda: [g["id"] for g in self.api.state(M)["groups"]]
        was = ids()
        self.do("move_group", group=g2, step=-1)
        self.assertNotEqual(ids(), was)
        with self.assertRaises(BudgetError):
            self.do("delete_group", group=g2)
        self.do("move_category", cat=c, group=self.gid)
        self.do("delete_group", group=g2)
        self.assertNotIn(g2, ids())

    def test_deleting_a_category_with_history_moves_it(self):
        self.txn()
        with self.assertRaises(BudgetError):
            self.do("delete_category", cat=self.food)
        with self.assertRaises(BudgetError):
            self.do("delete_category", cat=self.food, replacement=self.food)
        self.do("delete_category", cat=self.food, replacement=self.rent)
        self.assertEqual(self.cat(self.rent, "2026-11")["activity"], -1250)
        empty = self.do("add_category", group=self.gid, name="Empty")["id"]
        self.do("delete_category", cat=empty)

    def test_scheduled(self):
        future = (dt.date.today() + dt.timedelta(days=5)).isoformat()
        self.do("save_scheduled", account=self.acct, next_date=future, frequency="monthly", payee="Rent", category=self.rent, memo="", outflow="500", inflow="")
        s = self.api.scheduled()
        self.assertEqual((s["rows"][0]["payee"], s["rows"][0]["amount"]), ("Rent", -50000))
        sid = s["rows"][0]["id"]
        self.do("enter_scheduled", id=sid)
        self.assertGreater(self.api.scheduled()["rows"][0]["next_date"], future)
        self.assertEqual(sum(1 for r in self.api.register()["rows"] if r["payee"] == "Rent"), 1)
        self.do("save_scheduled", id=sid, account=self.acct, next_date=future, frequency="once", payee="Rent", category=self.rent, memo="", outflow="1", inflow="")
        self.assertEqual(self.api.scheduled()["rows"][0]["amount"], -100)
        self.do("delete_scheduled", id=sid)
        self.assertEqual(self.api.scheduled()["rows"], [])
        today = dt.date.today().isoformat()
        out = self.do("save_scheduled", account=self.acct, next_date=today, frequency="once", payee="Now", category=None, memo="", outflow="1", inflow="")
        self.assertIn("Entered 1", out["message"])
        for bad in (dict(frequency="x"), dict(outflow=""), dict(next_date="x"), dict(transfer_account=self.acct)):
            with self.assertRaises(BudgetError, msg=bad):
                self.do("save_scheduled", **{**dict(account=self.acct, next_date=future, frequency="monthly", outflow="1"), **bad})

    def test_reports_match_the_engine(self):
        self.txn(date=f"{M}-03", outflow="12")
        self.txn(date=f"{M}-04", category=None, payee="Pay", outflow="", inflow="300")
        r = self.api.reports(M, 3)
        self.assertEqual(r["spending"][0]["items"][0], {"name": "Food", "amount": 1200})
        last = r["income"][-1]
        self.assertEqual((last["income"], last["expense"], last["net"]), (30000, 1200, 28800))
        self.assertEqual(r["net_worth"][-1]["net"], 100000 - 1200 + 30000)
        with self.assertRaises(BudgetError):
            self.api.reports(M, 5)

    def test_plan_is_visual_only(self):
        rta = self.api.state(M)["rta"]
        p = self.api.plan(M)
        self.assertEqual(([b["percent"] for b in p["buckets"]], p["total"]), ([70, 20, 10], 100))
        self.do("save_plan", buckets=[dict(name="Bills", percent=50), dict(name="Save", percent=50)], income="1000")
        p = self.api.plan(M)
        self.assertEqual((p["fixed"], [b["amount"] for b in p["buckets"]]), (100000, [50000, 50000]))
        self.do("save_plan", buckets=[dict(name="Bills", percent=100)], income="")
        self.assertIsNone(self.api.plan(M)["fixed"])
        self.assertEqual(self.api.state(M)["rta"], rta)
        for bad in (dict(buckets=[]), dict(buckets=[dict(name="x", percent=101)]), dict(buckets=[dict(name="x", percent=True)]), dict(buckets=[dict(name="x", percent=1)], income="abc")):
            with self.assertRaises(BudgetError, msg=bad):
                self.do("save_plan", **bad)

    def test_export_and_settings(self):
        self.txn(outflow="12")
        text = self.api.export_csv().decode()
        self.assertIn("Cava", text.splitlines()[-1] + text)
        self.assertTrue(text.startswith("Account,Date,Payee"))
        self.do("settings", name="Home", currency="€")
        s = self.api.state(M)
        self.assertEqual((s["name"], s["currency"]), ("Home", "€"))
        self.do("settings", name="", currency="$")
        self.assertEqual(self.api.state(M)["name"], "My Budget")
        with self.assertRaises(BudgetError):
            self.do("settings", name="x", currency="toolong")

    def test_targets(self):
        self.do("target", cat=self.food, kind="by_date", amount="600", date="2027-01-15")
        self.assertIn("$600.00", self.cat(self.food)["goal"]["text"])
        self.do("target", cat=self.food, kind="income_pct", percent="25", payee="Stripe")
        self.txn(date=f"{M}-05", category=None, payee="Stripe", outflow="", inflow="100")
        self.assertEqual(self.cat(self.food)["assigned"], 2500)
        self.do("target", cat=self.food, kind=None)
        self.assertIsNone(self.cat(self.food)["goal"])
        for bad in (dict(kind="monthly", amount="0"), dict(kind="by_date", amount="5", date=""), dict(kind="x"),
                    dict(kind="income_pct", percent="200", payee="a"), dict(kind="income_pct", percent="5", payee="")):
            with self.assertRaises(BudgetError, msg=bad):
                self.do("target", cat=self.food, **bad)

    def test_new_group_and_category(self):
        gid = self.do("add_group", name="Fun")["id"]
        cid = self.do("add_category", group=gid, name="Games")["id"]
        self.assertEqual(self.cat(cid)["name"], "Games")
        with self.assertRaises(BudgetError):
            self.do("add_category", group=999, name="X")
        with self.assertRaises(BudgetError):
            self.do("add_group", name="  ")

    def test_refuses_bad_input(self):
        for call in (lambda: self.api.state("2026-13"), lambda: self.api.state("../x"), lambda: self.do("nope"),
                     lambda: self.do("__init__"), lambda: self.do("assign", month=M, cat="1", amount="1"),
                     lambda: self.do("assign", month=M, cat=self.food, amount="1e400"),
                     lambda: self.do("assign", month=M, cat=self.food, amount="9" * 40)):
            with self.assertRaises(BudgetError):
                call()
        rta = self.api.state(M)["groups"]
        b = Budget(self.path); rta_id = b.rta_id; b.close()
        with self.assertRaises(BudgetError):
            self.do("assign", month=M, cat=rta_id, amount="1")

    def test_a_refused_change_leaves_no_undo_step(self):
        with self.assertRaises(BudgetError):
            self.do("assign", month=M, cat=self.food, amount="oops")
        with self.assertRaises(BudgetError):
            self.txn(date="nope")
        self.assertIsNone(self.api.state(M)["undo"])

    def test_unplanned_spending_suggests_a_small_goal(self):
        self.do("save_txn", account=self.acct, date=f"{M}-03", payee="Etsy", category=self.food, memo="", outflow="12", inflow="")
        found = self.api.state(M)["unplanned"]
        self.assertEqual([(x["name"], x["spent"], x["suggest"]) for x in found], [("Food", 1200, 1500)])
        self.do("target", cat=self.food, kind="monthly", amount="15")
        self.assertEqual(self.api.state(M)["unplanned"], [])
        self.do("target", cat=self.food, kind=None)
        self.do("dismiss_unplanned", cat=self.food)
        self.assertEqual(self.api.state(M)["unplanned"], [])
        self.do("undo")  # undoing other things doesn't bring back a dismissed suggestion
        self.assertEqual([x for x in self.api.state(M)["unplanned"] if x["name"] == "Food"], [])

    def test_balances_for_other_tools(self):
        self.do("assign", month=__import__("finance_budget.money", fromlist=["this_month"]).this_month(), cat=self.food, amount="5")
        self.assertEqual(self.api.balances(["food", "nope"]), {"Food": 500})

    def test_backup_is_made_on_first_use(self):
        self.api.state(M)
        self.assertTrue(os.listdir(os.path.join(self.tmp.name, "backups")))


BOFA = """Description,,Summary Amt.
Beginning balance as of 10/13/2026,,"1,000.00"
Total credits,,"100.00"
Total debits,,"-42.50"
Ending balance as of 10/20/2026,,"1,057.50"

Date,Description,Amount,Running Bal.
10/13/2026,Beginning balance as of 10/13/2026,,"1,000.00"
10/14/2026,"CAVA 123 DC","-12.50","987.50"
10/15/2026,"UBER TRIP","-30.00","957.50"
10/16/2026,"PAYROLL ACME","100.00","1,057.50"
"""
CHASE = """Details,Posting Date,Description,Amount,Type,Balance
DEBIT,11/01/2026,"NEW STORE",-5.25,DEBIT_CARD,10.00
"""


class Import(Api):
    def setUp(self):
        super().setUp()
        self.file = os.path.join(self.tmp.name, "stmt.csv")
        with open(self.file, "w") as f:
            f.write(BOFA)
        b = Budget(self.path)
        b.conn.execute("UPDATE transactions SET date='2026-10-01' WHERE kind='starting'")
        self.uber = b.add_category(self.gid, "Uber")
        b.changed()
        b.close()

    def preview(self, **over):
        return self.api.import_preview(self.file, {"account": self.acct, **over})

    def commit(self, preview=None, **over):
        preview = preview or self.preview(**{k: v for k, v in over.items() if k not in ("keep", "categories")})
        data = {"account": self.acct, "keep": [r["id"] for r in preview["rows"]], "categories": {}, **over}
        return self.api.import_commit(self.file, data)

    def count(self):
        return len(self.api.register(self.acct)["rows"])

    def test_preview_changes_nothing(self):
        before = self.count()
        p = self.preview()
        self.assertEqual([r["payee"] for r in p["rows"]], ["CAVA 123 DC", "UBER TRIP", "PAYROLL ACME"])
        self.assertEqual([r["amount"] for r in p["rows"]], [-1250, -3000, 10000])
        self.assertTrue(p["is_first"])
        self.assertEqual(self.count(), before)
        self.assertIsNone(self.api.state(M)["undo"])

    def test_engine_suggests_categories(self):
        rows = {r["payee"]: r for r in self.preview()["rows"]}
        self.assertEqual(rows["UBER TRIP"]["category"], self.uber)
        self.assertIsNone(rows["CAVA 123 DC"]["category"])

    def test_import_then_nothing_new(self):
        self.assertEqual(self.commit()["count"], 3)
        self.assertEqual(self.preview()["rows"], [])
        self.assertEqual(self.preview()["imported_before"], 3)
        self.assertFalse(self.preview()["is_first"])
        with self.assertRaises(BudgetError):
            self.commit(keep=["anything"])

    def test_balances_match_the_terminal_importer(self):
        self.commit()
        twin = Budget(self.path)
        balance = twin.account(self.acct)["balance"]
        twin.close()
        self.assertEqual(balance, 100000 - 1250 - 3000 + 10000)
        self.assertEqual(self.api.state("2026-10")["accounts"][0]["balance"], balance)

    def test_choosing_rows_and_categories(self):
        p = self.preview()
        ids = {r["payee"]: r["id"] for r in p["rows"]}
        self.commit(p, keep=[ids["CAVA 123 DC"]], categories={ids["CAVA 123 DC"]: self.food})
        rows = self.api.register(self.acct)["rows"]
        self.assertEqual([r["payee"] for r in rows if r["kind"] == "normal"], ["CAVA 123 DC"])
        self.assertEqual(rows[0]["category_name"], "Food")
        self.assertEqual({r["payee"] for r in self.preview()["rows"]}, {"UBER TRIP", "PAYROLL ACME"})

    def test_undo_removes_the_whole_import(self):
        before = self.count()
        self.commit()
        self.do("undo")
        self.assertEqual(self.count(), before)

    def test_start_date_leaves_older_out(self):
        p = self.preview(start="2026-10-15")
        self.assertEqual(len(p["rows"]), 2)
        self.assertEqual(p["before_start"], 1)
        with self.assertRaises(BudgetError):
            self.preview(start="2027-01-01")

    def test_hand_entered_transaction_isnt_doubled(self):
        self.do("save_txn", account=self.acct, date="2026-10-14", payee="Cava", category=self.food, memo="", outflow="12.50", inflow="")
        p = self.preview()
        self.assertEqual(p["entered"], 1)
        self.assertEqual(len(p["rows"]), 2)

    def test_other_banks_and_new_accounts(self):
        aid = self.do("add_account", name="Chase", type="checking", balance="10", date="2026-10-01")["id"]
        with open(self.file, "w") as f:
            f.write(CHASE)
        p = self.api.import_preview(self.file, {"account": aid})
        self.assertEqual((p["rows"][0]["payee"], p["rows"][0]["amount"]), ("NEW STORE", -525))
        self.api.import_commit(self.file, {"account": aid, "keep": [p["rows"][0]["id"]], "categories": {}})
        self.assertEqual(self.api.register(aid)["rows"][0]["payee"], "NEW STORE")

    def test_flip_signs_for_credit_cards(self):
        card = self.do("add_account", name="Card", type="credit", balance="50", date="2026-10-01")["id"]
        self.assertEqual(next(a for a in self.api.state(M)["accounts"] if a["id"] == card)["balance"], -5000)
        flipped = self.api.import_preview(self.file, {"account": card, "invert": True})
        self.assertEqual(flipped["rows"][0]["amount"], 1250)

    def test_bad_files_get_a_message_and_change_nothing(self):
        before = self.count()
        for content in ("", "not,a,statement\nat,all,here\n", "\x00\x01binary"):
            with open(self.file, "w") as f:
                f.write(content)
            with self.assertRaises(BudgetError, msg=repr(content)):
                self.preview()
        self.assertEqual(self.count(), before)

    def test_bad_requests(self):
        for over in (dict(keep="x"), dict(categories="x")):
            with self.assertRaises(BudgetError):
                self.commit(**over)
        p = self.preview()
        with self.assertRaises(BudgetError):
            self.commit(p, categories={p["rows"][0]["id"]: 999})
        with self.assertRaises(BudgetError):
            self.api.import_preview(self.file, {"account": 999})
        self.assertIsNone(self.api.state(M)["undo"])

    def test_add_account_rules(self):
        aid = self.do("add_account", name="Savings", type="savings", balance="100", date="2026-10-01")["id"]
        self.assertIn(aid, [a["id"] for a in self.api.state(M)["accounts"]])
        for bad in (dict(name="Savings", type="savings"), dict(name=" ", type="savings"), dict(name="X", type="nope"),
                    dict(name="X", type="savings", balance="oops")):
            with self.assertRaises(BudgetError, msg=bad):
                self.do("add_account", date="2026-10-01", **bad)


if __name__ == "__main__":
    unittest.main()
