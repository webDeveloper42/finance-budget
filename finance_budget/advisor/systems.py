"""Budgeting systems Penny can coach by. The chosen one is saved in Penny's database and rides
along in the system prompt (and a one-line reminder on every message), so advice stays inside it."""
from __future__ import annotations

import json
import re

from .. import money

# key -> (name, other names people type, percent split or None, rules for the model)
SYSTEMS = {
    "zero-based": ("Zero-based budgeting", ("zero based", "zerobased", "zbb", "every dollar a job", "default"), None,
             "Give every dollar a job until Ready to Assign is $0, break irregular costs into monthly "
             "targets, cover overspending by moving money between categories, and work toward living on "
             "last month's income (Age of Money 30+ days)."),
    "50-30-20": ("50/30/20 rule", ("503020", "50 30 20"),
                 [("Needs", 50), ("Wants", 30), ("Savings & debt payoff", 20)],
                 "Split after-tax income: 50% needs (housing, groceries, utilities, insurance, transport, "
                 "minimum payments), 30% wants (dining out, shopping, entertainment, subscriptions, travel), "
                 "20% savings and extra debt payments. Sort their categories into these three buckets, "
                 "judge every spending question by which bucket it comes from and whether that bucket "
                 "still has room, and if needs run over 50% say so and take the difference out of wants."),
    "70-20-10": ("70/20/10 plan", ("702010", "70 20 10"),
                 [("Living expenses", 70), ("Savings & investing", 20), ("Debt / giving", 10)],
                 "Split income: 70% living expenses (all bills, food, transport and fun money), 20% savings "
                 "and investing, 10% extra debt payments or giving. Judge every spending question against "
                 "the 70% living bucket; savings and debt/giving money is not for spending. The budget app "
                 "shows this plan with key `5`."),
    "80-20": ("Pay yourself first (80/20)", ("8020", "80 20", "pay yourself first", "pyf", "reverse budget",
                                             "reverse budgeting"),
              [("Savings (first)", 20), ("Everything else", 80)],
              "Move 20% of every paycheck to savings the day it arrives, before any spending. The other 80% "
              "covers bills and spending with no further tracking needed. Every answer protects the 20% "
              "first: never suggest dipping into it for wants; adjust spending in the 80% instead."),
    "envelope": ("Envelope system", ("envelopes", "cash envelope", "cash envelopes", "cash stuffing",
                                     "envelope budgeting"), None,
                 "Each category is an envelope filled once per payday. When an envelope is empty, spending "
                 "in it stops until the next refill; don't suggest moving money from another envelope "
                 "except for true emergencies, and then name it a rare exception. Encourage cash or "
                 "debit for flexible categories, not credit cards."),
    "baby-steps": ("Dave Ramsey's Baby Steps", ("ramsey", "dave ramsey", "baby steps", "7 baby steps",
                                                "seven baby steps"), None,
                   "Work the steps in order, one at a time: 1) $1,000 starter emergency fund; 2) pay off all "
                   "debt except the house with the debt snowball (smallest balance first, regardless of "
                   "rate); 3) 3–6 months of expenses in a full emergency fund; 4) invest 15% of income for "
                   "retirement; 5) save for children's college; 6) pay off the home early; 7) build wealth "
                   "and give. Say which step they're on from the budget, keep every answer focused on that "
                   "step, recommend snowball over avalanche, and discourage new debt and credit cards."),
}
DEFAULT = "zero-based"


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def find(text: str) -> str | None:
    """Preset key for whatever the person typed ('50/30/20', 'dave ramsey', 'Envelope system')."""
    t = _norm(text)
    for key, (name, aliases, *_rest) in SYSTEMS.items():
        if t in {_norm(key), _norm(name), *(_norm(a) for a in aliases)}:
            return key
    return None


def load(raw: str | None) -> dict:
    """Saved setting -> {"key": preset or "custom", "rules": custom text}."""
    try:
        d = json.loads(raw or "")
    except ValueError:
        d = None
    if not isinstance(d, dict) or not (d.get("key") in SYSTEMS or d.get("key") == "custom" and d.get("rules")):
        return {"key": DEFAULT}
    return d


def name(s: dict) -> str:
    return "Custom: " + s.get("name", "my own system") if s["key"] == "custom" else SYSTEMS[s["key"]][0]


def split(s: dict, b) -> list | None:
    """Percent buckets; the 70/20/10 plan uses the person's own percents from the budget app."""
    if s["key"] == "custom":
        return None
    buckets = SYSTEMS[s["key"]][2]
    if s["key"] == "70-20-10":
        try:
            buckets = json.loads(b.get("plan_70_20_10", "") or "{}").get("buckets") or buckets
        except ValueError:
            pass
    return buckets


def prompt(s: dict, b, income: int | None = None) -> str:
    """The system-prompt section. `income` (cents per typical month) turns percents into dollars."""
    rules = s["rules"] if s["key"] == "custom" else SYSTEMS[s["key"]][3]
    out = [f"THE PERSON'S BUDGETING SYSTEM: {name(s)}", f"Rules: {rules}"]
    buckets = split(s, b)
    if buckets:
        line = "Split: " + ", ".join(f"{n} {p}%" for n, p in buckets)
        if income:
            line += f". On their typical income of {money.fmt(income)}/month that is " + ", ".join(
                f"{n} {money.fmt(round(income * p / 100))}" for n, p in buckets)
        out.append(line)
    if s["key"] != DEFAULT:
        out.append("They chose this system. Every budgeting answer must follow it: where it differs from "
                   "THE ZERO-BASED METHOD or GENERAL PRIORITIES above, this system wins. The budget app still works "
                   "with Ready to Assign and categories; use it as the tool to carry out THEIR system. "
                   "If they ask for something the system advises against, say so kindly and give the "
                   "option that fits the system.")
    return "\n".join(out)


def reminder(s: dict) -> str:
    """Repeated beside each message: a 3B model forgets rules that sit a page up."""
    if s["key"] == DEFAULT:
        return ""
    return f"\n\n(Answer within their budgeting system, {name(s)}.)"


def menu() -> list[tuple[str, str]]:
    return [(k, v[0]) for k, v in SYSTEMS.items()]
