import datetime as dt
import os
import tempfile
import unittest

from finance_budget import importer
from finance_budget.model import Budget


class ImporterTests(unittest.TestCase):
    def test_csv_debit_credit(self):
        rows = importer.parse_csv("Posted Date,Description,Debit,Credit\n10/02/2026,COFFEE,5.75,\n10/05/2026,PAY,,1500.00\n")
        self.assertEqual([(r.date, r.payee, r.amount) for r in rows],
                         [(dt.date(2026, 10, 2), "COFFEE", -575), (dt.date(2026, 10, 5), "PAY", 150000)])

    def test_csv_amount_semicolon_parens(self):
        rows = importer.parse_csv("Date;Payee;Amount\n2026-01-03;Shop;(12.00)\n2026-01-04;Refund;3.50\n")
        self.assertEqual([r.amount for r in rows], [-1200, 350])

    def test_ofx(self):
        rows = importer.parse_ofx("<OFX><STMTTRN><DTPOSTED>20261008<TRNAMT>-23.40<FITID>A1<NAME>SHELL</STMTTRN></OFX>")
        self.assertEqual((rows[0].date, rows[0].amount, rows[0].import_id), (dt.date(2026, 10, 8), -2340, "ofx:A1"))

    def test_import_dedupes(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(path)
        b = Budget(path)
        try:
            aid = b.add_account("Chk", "checking", 0, dt.date(2026, 1, 1))
            csv = "Date,Description,Amount\n2026-01-02,A,-1\n2026-01-02,A,-1\n"
            rows = importer.mark_duplicates(b, aid, importer.parse_csv(csv))
            self.assertEqual(importer.do_import(b, aid, rows), 2)  # same-day twins both kept
            rows = importer.mark_duplicates(b, aid, importer.parse_csv(csv))
            self.assertEqual(importer.do_import(b, aid, rows), 0)
        finally:
            b.close()
            os.unlink(path)

    def test_exact_duplicates_across_file_formats(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(path)
        b = Budget(path)
        try:
            aid = b.add_account("Chk", "checking", 0, dt.date(2026, 1, 1))
            ofx = ("<OFX><STMTTRN><DTPOSTED>20261008<TRNAMT>-23.40<FITID>A1<NAME>SHELL</STMTTRN>"
                   "<STMTTRN><DTPOSTED>20261009<TRNAMT>-4.00<FITID>A2<NAME>COFFEE</STMTTRN></OFX>")
            self.assertEqual(importer.do_import(b, aid, importer.mark_duplicates(b, aid, importer.parse_ofx(ofx))), 2)
            # the same transactions from a CSV (different import ids): same name, date and amount are dropped,
            # a second identical coffee that day is new, and so is the same name with another amount
            csv = ("Date,Description,Amount\n2026-10-08,Shell,-23.40\n2026-10-09,COFFEE,-4.00\n"
                   "2026-10-09,COFFEE,-4.00\n2026-10-09,COFFEE,-4.50\n")
            rows = importer.mark_duplicates(b, aid, importer.parse_csv(csv))
            self.assertEqual([r.duplicate for r in rows], [True, True, False, False])
            self.assertFalse(any(r.entered for r in rows))
        finally:
            b.close()
            os.unlink(path)

    def test_hand_entered_deposit_and_first_import_start(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(path)
        b = Budget(path)
        try:
            aid = b.add_account("Chk", "checking", 100000, dt.date(2026, 10, 1))
            # paycheck typed in on payday; the bank posts it two days later
            b.save_transaction(None, aid, dt.date(2026, 10, 15), "Payroll", b.rta_id, "", 150000)
            self.assertTrue(importer.is_first_import(b, aid))
            rows = importer.parse_csv("Date,Description,Amount\n2026-09-20,OLD,-10\n2026-10-01,COFFEE,-5\n"
                                      "2026-10-17,ACME DIRECT DEP,1500\n2026-10-30,ACME DIRECT DEP,1500\n")
            start = importer.default_start(b, aid, rows)
            self.assertEqual(start, dt.date(2026, 10, 1))  # the starting balance date
            kept = importer.since(rows, start)
            importer.mark_duplicates(b, aid, kept)
            self.assertEqual([(r.payee, r.duplicate, r.entered) for r in kept],
                             [("COFFEE", False, False), ("ACME DIRECT DEP", True, True),
                              ("ACME DIRECT DEP", False, False)])  # next paycheck is too far away to match
            self.assertEqual(importer.do_import(b, aid, kept), 2)
            self.assertFalse(importer.is_first_import(b, aid))
            self.assertEqual(b.account(aid)["balance"], 100000 + 150000 - 500 + 150000)
        finally:
            b.close()
            os.unlink(path)

    def test_csv_without_header(self):  # Wells Fargo
        rows = importer.parse_csv('"10/02/2026","-5.75","*","","PURCHASE AUTHORIZED ON 10/01 STARBUCKS"\n'
                                  '"10/03/2026","1500.00","*","","DIRECT DEP ACME"\n')
        self.assertEqual([(r.date, r.amount, r.payee) for r in rows],
                         [(dt.date(2026, 10, 2), -575, "PURCHASE AUTHORIZED ON 10/01 STARBUCKS"),
                          (dt.date(2026, 10, 3), 150000, "DIRECT DEP ACME")])

    def test_csv_summary_rows_and_times(self):  # Bank of America preamble; dates with times
        rows = importer.parse_csv('Description,,Summary Amt.\nBeginning balance as of 10/01/2026,,"1,000.00"\n\n'
                                  'Date,Description,Amount,Running Bal.\n'
                                  '10/01/2026,Beginning balance as of 10/01/2026,,"1,000.00"\n'
                                  '10/03/2026,"DIRECT DEP","2,000.00","3,000.00"\n')
        self.assertEqual([(r.payee, r.amount) for r in rows], [("DIRECT DEP", 200000)])
        rows = importer.parse_csv("Date,Description,Amount\n2026-10-02 14:33,Coffee,-5.75\n")
        self.assertEqual(rows[0].date, dt.date(2026, 10, 2))

    def test_first_import_skips_rows_in_starting_balance(self):
        # the starting balance was typed in after SMARTRIP and TEMU posted, though the bank dates them later
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(path)
        b = Budget(path)
        try:
            aid = b.add_account("Chk", "checking", 39805, dt.date(2026, 10, 11))
            head = 'Date,Description,Amount,Running Bal.\n10/13/2026,Beginning balance as of 10/13/2026,,"423.32"\n'
            lines = ['10/13/2026,SMARTRIP,"-10.00","413.32"\n', '10/13/2026,TEMU,"-15.27","398.05"\n',
                     '10/13/2026,ETSY,"-6.81","391.24"\n', '10/19/2026,ANTHROPIC,"-22.30","368.94"\n']
            for body in (lines, lines[::-1]):  # oldest first (Bank of America) and newest first
                rows = importer.mark_duplicates(b, aid, importer.parse_csv(head + "".join(body)))
                self.assertEqual(sorted(r.payee for r in rows if r.counted), ["SMARTRIP", "TEMU"])
                self.assertEqual(sorted(r.payee for r in rows if not r.duplicate), ["ANTHROPIC", "ETSY"])
            # a running balance that doesn't add up isn't trusted
            rows = importer.mark_duplicates(b, aid, importer.parse_csv(
                head + '10/13/2026,A,"-10.00","398.05"\n10/14/2026,B,"-5.00","300.00"\n'))
            self.assertFalse(any(r.counted for r in rows))
            importer.do_import(b, aid, importer.mark_duplicates(b, aid, importer.parse_csv(head + "".join(lines))))
            self.assertEqual(b.account(aid)["balance"], 36894)
            # a newer statement reaching back to the same day skips them again, and adds only what's new
            newer = head + "".join(lines) + '10/21/2026,MINT MOBILE,"-15.00","353.94"\n'
            rows = importer.mark_duplicates(b, aid, importer.parse_csv(newer))
            self.assertEqual([r.payee for r in rows if not r.duplicate], ["MINT MOBILE"])
            self.assertEqual(sum(r.counted for r in rows), 2)
            # the balance returning to the starting amount after imported rows isn't a match
            later = ("Date,Description,Amount,Running Bal.\n" + "".join(lines[2:])
                     + '10/22/2026,REFUND,"29.11","398.05"\n10/23/2026,COFFEE,"-4.00","394.05"\n')
            rows = importer.mark_duplicates(b, aid, importer.parse_csv(later))
            self.assertFalse(any(r.counted for r in rows))
            self.assertEqual([r.payee for r in rows if not r.duplicate], ["REFUND", "COFFEE"])
        finally:
            b.close()
            os.unlink(path)

    def test_csv_type_column_and_pending(self):
        rows = importer.parse_csv("Date,Description,Amount,Type\n2026-10-02,Coffee,5.75,Debit\n2026-10-03,Pay,20,Credit\n")
        self.assertEqual([r.amount for r in rows], [-575, 2000])
        rows = importer.parse_csv("Status,Date,Description,Debit,Credit\nPending,10/04/2026,UBER,22.10,\n")
        self.assertTrue(rows[0].pending)

    def test_payee_key(self):
        self.assertEqual(importer.payee_key("STARBUCKS STORE 12345 SEATTLE WA"), "starbucks store")
        self.assertEqual(importer.payee_key("SQ *BLUE BOTTLE 8812"), "blue bottle")
        self.assertEqual(importer.payee_key("AMAZON.COM*AB12CD"), "amazon com")
        self.assertEqual(importer.payee_key("KROGER #123"), "kroger")

    def test_import_categories_and_flip(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(path)
        b = Budget(path)
        try:
            g = b.add_group("Needs")
            coffee = b.add_category(g, "Coffee")
            chk = b.add_account("Chk", "checking", 0, dt.date(2026, 1, 1))
            b.save_transaction(None, chk, dt.date(2026, 1, 5), "STARBUCKS STORE 111", coffee, "", -500)
            rows = importer.parse_csv("Date,Description,Amount\n2026-02-01,STARBUCKS STORE 999 SEATTLE,-4.50\n"
                                      "2026-02-02,ACME PAYROLL,1000\n2026-02-03,NEW PLACE,-3\n")
            plan = importer.plan_import(b, chk, importer.mark_duplicates(b, chk, rows))
            self.assertEqual([c for _, _, c in plan], [coffee, b.rta_id, None])
            # a deposit is income even when its name matches a spending category or payee;
            # a refund goes back to the category its payee's deposits went to before
            venmo = b.add_category(g, "Venmo")
            b.save_transaction(None, chk, dt.date(2026, 1, 6), "STARBUCKS STORE 111", coffee, "", 300)
            rows = importer.parse_csv("Date,Description,Amount\n2026-02-04,VENMO CASHOUT,50\n"
                                      "2026-02-05,STARBUCKS STORE 222,2\n2026-02-06,VENMO PAYMENT,-20\n")
            plan = importer.plan_import(b, chk, importer.mark_duplicates(b, chk, rows))
            self.assertEqual([c for _, _, c in plan], [b.rta_id, coffee, venmo])
            uber = b.add_category(g, "Uber")
            mint = b.add_category(g, "Mint Mobile")
            rent = b.add_category(g, "Rent/Mortgage")
            names = importer.CategoryNames(b)
            self.assertEqual([names.match(p) for p in ("UBER   *TRIP HELP.UBER.COM", "MINT MOBILE 800-683-7392",
                                                       "ONLINE MORTGAGE PMT", "MINTY FRESH")],
                             [uber, mint, rent, None])
            card = b.add_account("Amex", "credit", 0, dt.date(2026, 1, 1))
            rows = importer.parse_csv("Date,Description,Amount\n2026-02-01,SHOP,54.20\n2026-02-02,SHOP2,10\n"
                                      "2026-02-06,AUTOPAY PAYMENT,-200\n")
            self.assertTrue(importer.suggest_flip(b, card, rows))
            self.assertFalse(importer.suggest_flip(b, chk, rows))
            importer.do_import(b, card, importer.mark_duplicates(b, card, rows))
            self.assertEqual(b.account(card)["balance"], -5420 - 1000 + 20000)
        finally:
            b.close()
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
