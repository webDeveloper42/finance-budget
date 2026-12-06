"""Realistic sample budget for trying the app out."""
from __future__ import annotations

import datetime as dt
import random

from .money import add_months_to_date, month_add, month_of


def seed_demo(b):
    rnd = random.Random(42)
    today = dt.date.today()
    start = add_months_to_date(today.replace(day=1), -3)
    b.seed_default_categories()
    cats = {c["name"]: c["id"] for c in b.categories()}

    chk = b.add_account("Checking", "checking", 285000, start)
    sav = b.add_account("Savings", "savings", 820000, start)
    cash = b.add_account("Wallet", "cash", 12000, start)
    visa = b.add_account("Visa Rewards", "credit", -45000, start)
    b.add_account("House", "asset", 32000000, start)
    mort = b.add_account("Mortgage", "liability", -24850000, start)
    b.add_account("Brokerage", "investment", 1450000, start)

    def t(acct, day, payee, cat, amount, memo="", transfer=None):
        if day > today:
            return
        cid = cats.get(cat) if cat else None
        if cat == "RTA":
            cid = b.rta_id
        cleared = "c" if (today - day).days > 3 else "u"
        b.save_transaction(None, acct, day, payee, cid, memo, amount, cleared=cleared,
                           transfer_account_id=transfer, commit=False)

    # paychecks every other Friday
    d = start + dt.timedelta(days=(4 - start.weekday()) % 7)
    while d <= today:
        t(chk, d, "Acme Corp Payroll", "RTA", 241500)
        d += dt.timedelta(days=14)

    m = start
    while m <= today:
        def day(n):
            return m.replace(day=min(n, 28))
        t(chk, day(3), "City Power & Light", "Electric", -rnd.randint(6500, 11500))
        t(chk, day(5), "Municipal Water", "Water", -rnd.randint(3200, 4800))
        t(visa, day(8), "Fiber Internet Co", "Internet", -6999)
        t(visa, day(12), "Mobile Carrier", "Phone", -5500)
        t(chk, day(15), "State Farm", "Insurance", -13200)
        t(visa, day(2), "Netflix", "Subscriptions", -1549)
        t(visa, day(9), "Spotify", "Subscriptions", -1199)
        t(visa, day(20), "Planet Fitness", "Hobbies", -2499)
        t(chk, day(16), "", None, -50000, "Monthly savings", transfer=sav)
        for wk in range(4):
            t(visa, day(2 + wk * 7), rnd.choice(["Trader Joe's", "Kroger", "Whole Foods", "Costco"]),
              "Groceries", -rnd.randint(6000, 16000))
            t(visa, day(4 + wk * 7), rnd.choice(["Chipotle", "Thai Basil", "Joe's Pizza", "Sushi Zen", "Starbucks"]),
              "Dining Out", -rnd.randint(900, 5200))
            t(visa, day(6 + wk * 7), rnd.choice(["Shell", "Chevron", "Costco Gas"]), "Transportation",
              -rnd.randint(3500, 5600))
        t(cash, day(11), "Farmers Market", "Groceries", -rnd.randint(1500, 3000))
        t(visa, day(18), rnd.choice(["Amazon", "Target", "Best Buy"]), "Shopping", -rnd.randint(2000, 9000))
        t(visa, day(22), rnd.choice(["AMC Theatres", "Steam", "Ticketmaster"]), "Entertainment",
          -rnd.randint(1500, 6000))
        t(chk, day(1), "", "Rent/Mortgage", -145000, "Mortgage payment", transfer=mort)
        # pay the card in full on the 10th
        pay_day = day(10)
        if pay_day <= today:
            owed = b.q1("SELECT COALESCE(SUM(amount), 0) AS s FROM transactions WHERE account_id=? AND date<?",
                        (visa, pay_day.isoformat()))["s"]
            if owed < 0:
                t(chk, pay_day, "", None, owed, "Card payment", transfer=visa)
        m = add_months_to_date(m, 1)

    plan = {"Rent/Mortgage": 145000, "Electric": 10000, "Water": 4500, "Internet": 6999, "Phone": 5500,
            "Insurance": 13200, "Groceries": 55000, "Transportation": 22000, "Medical": 5000,
            "Household": 6000, "Personal Care": 4000, "Dining Out": 15000, "Entertainment": 6000,
            "Shopping": 7000, "Subscriptions": 2748, "Hobbies": 2499, "Auto Maintenance": 5000,
            "Home Maintenance": 4000, "Clothing": 5000, "Gifts": 5000, "Annual Fees": 2000,
            "Emergency Fund": 25000, "Vacation": 15000, "New Car": 10000}
    mm = month_of(start)
    while mm <= month_of(today):
        for name, amt in plan.items():
            if mm == month_of(today) and name in ("Vacation", "New Car", "Gifts", "Clothing"):
                continue  # leave some underfunded targets this month
            b.set_assigned(mm, cats[name], amt, commit=False)
        mm = month_add(mm, 1)
    visa_cc = b.q1("SELECT id FROM categories WHERE cc_account_id=?", (visa,))["id"]
    b.set_assigned(month_of(start), visa_cc, 45000, commit=False)

    b.x("UPDATE categories SET goal_type='monthly', goal_amount=? WHERE id=?", (145000, cats["Rent/Mortgage"]))
    b.x("UPDATE categories SET goal_type='monthly', goal_amount=? WHERE id=?", (55000, cats["Groceries"]))
    b.x("UPDATE categories SET goal_type='refill', goal_amount=? WHERE id=?", (15000, cats["Dining Out"]))
    b.x("UPDATE categories SET goal_type='balance', goal_amount=? WHERE id=?", (1500000, cats["Emergency Fund"]))
    b.x("UPDATE categories SET goal_type='by_date', goal_amount=?, goal_date=? WHERE id=?",
        (300000, add_months_to_date(today, 8).isoformat(), cats["Vacation"]))
    b.x("UPDATE categories SET goal_type='by_date', goal_amount=?, goal_date=? WHERE id=?",
        (60000, add_months_to_date(today, 2).replace(day=20).isoformat(), cats["Gifts"]))
    b.x("UPDATE categories SET goal_type='monthly', goal_amount=? WHERE id=?", (5000, cats["Clothing"]))
    b.x("UPDATE categories SET note=? WHERE id=?", ("Autopays on the 1st from Checking.", cats["Rent/Mortgage"]))

    nxt = add_months_to_date(today.replace(day=1), 1)
    b.save_scheduled(None, chk, nxt, "monthly", "", cats["Rent/Mortgage"], "Mortgage payment", -145000,
                    transfer_account_id=mort)
    b.save_scheduled(None, visa, nxt.replace(day=2), "monthly", "Netflix", cats["Subscriptions"], "", -1549)
    # park most of the leftover cash in the emergency fund, leaving a little to assign
    extra = b.rta(month_of(today))[0] - 41250
    if extra > 0:
        ef = cats["Emergency Fund"]
        b.set_assigned(month_of(start), ef, b.assigned(month_of(start), ef) + extra, commit=False)
    b.set("onboarded", "demo")
    b.changed()
