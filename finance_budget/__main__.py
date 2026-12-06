"""Entry point: `finance-budget` opens the app; subcommands for quick terminal use."""
from __future__ import annotations

import argparse
import curses
import os
import sys

from . import importer, money
from .model import Budget, default_path
from .money import fmt, parse_amount, parse_date, this_month


def _fix_term():
    """Fall back to a common terminfo entry if this terminal's is missing."""
    try:
        curses.setupterm()
    except curses.error:
        os.environ["TERM"] = "xterm-256color"


def run_tui(path, backup=True):
    os.environ.setdefault("ESCDELAY", "25")
    _fix_term()
    import locale
    locale.setlocale(locale.LC_ALL, "")
    from .tui.app import App
    b = Budget(path)
    if backup and not b.is_new:
        try:
            b.daily_backup()
        except OSError as e:  # a failed backup shouldn't keep you out of your budget
            print(f"warning: couldn't write today's backup: {e}", file=sys.stderr)
    try:
        curses.wrapper(lambda scr: App(scr, b).run())
    except KeyboardInterrupt:  # Ctrl+C quits quietly, like q (everything is already saved)
        pass
    finally:
        b.close()


def cmd_status(b, args):
    money.CURRENCY = b.get("currency", "$")
    b.process_scheduled()
    mv = b.month_view(this_month())
    print(f"\033[1m{b.get('name', 'My Budget')}\033[0m · {money.month_label(this_month())}")
    color = "32" if mv.rta > 0 else "31" if mv.rta < 0 else "90"
    print(f"Ready to Assign: \033[1;{color}m{fmt(mv.rta)}\033[0m")
    aom = b.age_of_money()
    if aom is not None:
        print(f"Age of Money:    {aom} days")
    print()
    for a in b.accounts(include_closed=False):
        c = "31" if a["balance"] < 0 else "0"
        print(f"  {a['name']:<24} \033[{c}m{fmt(a['balance']):>14}\033[0m")
    over = [c for c in mv.by_id.values() if c.m.available < 0]
    if over:
        print("\n\033[31mOverspent:\033[0m")
        for c in over:
            print(f"  {c.name:<24} {fmt(c.m.available):>14}")
    under = [c for c in mv.by_id.values() if c.goal and c.goal.underfunded]
    if under:
        print(f"\n\033[33mUnderfunded targets: {fmt(sum(c.goal.underfunded for c in under))}\033[0m")


def cmd_add(b, args):
    a = b.account_by_name(args.account)
    if not a:
        sys.exit(f"No account named '{args.account}'. Accounts: " + ", ".join(x["name"] for x in b.accounts()))
    amount = parse_amount(args.amount)
    if not args.inflow:
        amount = -abs(amount)
    cat = None
    if args.category:
        if args.category.lower() in ("rta", "ready to assign", "income"):
            cat = b.rta_id
        else:
            m = [c for c in b.categories() if c["name"].lower() == args.category.lower()]
            if not m:
                sys.exit(f"No category named '{args.category}'")
            cat = m[0]["id"]
    elif args.payee:
        cat = b.last_category_for(args.payee)
    if cat is None and amount > 0 and a["on_budget"]:
        cat = b.rta_id
    b.save_transaction(None, a["id"], parse_date(args.date or ""), args.payee or "", cat, args.memo or "", amount)
    print(f"Added {fmt(amount)} · {args.payee or ''} · {b.category_name(cat) or 'uncategorized'} → {a['name']}")


def cmd_import(b, args):
    a = b.account_by_name(args.account)
    if not a:
        sys.exit(f"No account named '{args.account}'")
    rows = importer.read_file(args.path)
    start = parse_date(args.since) if args.since else None
    if start is None and rows and importer.is_first_import(b, a["id"]):
        start = importer.default_start(b, a["id"], rows)
    kept = importer.since(rows, start)
    invert = args.invert if args.invert is not None else importer.suggest_flip(b, a["id"], kept)
    importer.mark_duplicates(b, a["id"], kept, invert)
    n = importer.do_import(b, a["id"], kept, invert)
    entered, counted = sum(r.entered for r in kept), sum(r.counted for r in kept)
    print(f"Imported {n} new transactions ({len(kept) - n - entered - counted} already imported, "
          f"{entered} you already entered, {counted} already in the starting balance, "
          f"{len(rows) - len(kept)} before {start or 'the start'} skipped)")


def cmd_export(b, args):
    n = importer.export_csv(b, args.path)
    print(f"Wrote {n} rows to {args.path}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="finance-budget", description="Finance Budget: local, private, zero-based budgeting. Run with no command for the terminal app.")
    ap.add_argument("-f", "--file", dest="budget_file", default=os.environ.get("FINANCE_BUDGET_FILE") or default_path(),
                    help="budget file (default: %(default)s)")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status", help="print Ready to Assign, balances and overspending")
    p = sub.add_parser("add", help="quickly add a transaction")
    p.add_argument("amount", help="amount (outflow unless --inflow); math allowed")
    p.add_argument("-a", "--account", required=True)
    p.add_argument("-p", "--payee")
    p.add_argument("-c", "--category")
    p.add_argument("-m", "--memo")
    p.add_argument("-d", "--date", help="t, y, 2026-10-03, 10/3 …")
    p.add_argument("-i", "--inflow", action="store_true")
    p = sub.add_parser("import", help="import a bank CSV/OFX file")
    p.add_argument("path", metavar="FILE")
    p.add_argument("-a", "--account", required=True)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--invert", action="store_const", const=True, help="flip signs (charges listed as positive)")
    g.add_argument("--as-is", dest="invert", action="store_const", const=False,
                   help="never flip signs (default: flip automatically for card files with positive charges)")
    p.add_argument("--since", metavar="DATE", help="skip transactions before DATE (first import into an account "
                   "defaults to the starting balance date)")
    p = sub.add_parser("export", help="export all transactions to CSV")
    p.add_argument("path", metavar="FILE")
    p = sub.add_parser("demo", help="open a throwaway budget filled with sample data")
    p.add_argument("--reset", action="store_true", help="rebuild the demo from scratch")
    sub.add_parser("web", help="open the budget page in your browser (finance-budget web --help)", add_help=False)
    sub.add_parser("sync", help="save your code changes to GitHub and get the latest (never your budget data)",
                   add_help=False)
    raw = sys.argv[1:] if argv is None else list(argv)
    if raw and raw[0] == "web":   # these two have their own options, so hand the rest over untouched
        from .server import main as web_main
        web_main(raw[1:])
        return
    if raw and raw[0] == "sync":
        script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "sync.sh")
        os.execvp("bash", ["bash", script, *raw[1:]])
    args = ap.parse_args(argv)

    if args.cmd == "demo":
        path = os.path.join(os.path.dirname(default_path()), "demo.db")
        if args.reset and os.path.exists(path):
            os.remove(path)
        if not os.path.exists(path):
            from .demo import seed_demo
            b = Budget(path)
            seed_demo(b)
            b.set("name", "Demo Budget")
            b.close()
        run_tui(path, backup=False)
        return
    try:
        _run(args)
    except KeyboardInterrupt:
        sys.exit(130)


def _run(args):
    if args.cmd is None:
        run_tui(args.budget_file)
        return
    b = Budget(args.budget_file)
    try:
        {"status": cmd_status, "add": cmd_add, "import": cmd_import, "export": cmd_export}[args.cmd](b, args)
    except ValueError as e:
        sys.exit(f"error: {e}")
    finally:
        b.close()


if __name__ == "__main__":
    main()
