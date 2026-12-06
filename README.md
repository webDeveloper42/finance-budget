# Finance Budget

Private, offline zero-based budgeting: a terminal app, a web page in your browser, and Penny,
an AI coach that runs on your own computer. No accounts, no bank connections, no cloud.
Your budget is one SQLite file on your machine, kept **outside** this folder, so it never reaches GitHub.

```
 ◆ Finance Budget │ My Budget          ‹  October 2026  ›                 $412.50
   Age of Money 83 days                     this month                Ready to Assign
──────────────────┬──────────────────────────────────────────────────────────────────
▌ ◈  Budget       │ CATEGORY                     ASSIGNED     ACTIVITY     AVAILABLE
  ◔  Reports      │ ▾ Bills                     $1,851.99   -$1,662.56      $257.33
  ↻  Scheduled    │   Rent/Mortgage ████████    $1,450.00   -$1,450.00        $0.00
  ≡  All Accounts │   Electric                    $100.00      -$97.41       $50.96
```

## Set up on a Mac

```bash
git clone git@github.com:webDeveloper42/finance-budget.git ~/finance-budget
cd ~/finance-budget
./setup-mac.sh
```

The script checks for Python 3.9+ (installing Apple's Command Line Tools or Homebrew Python if
needed; nothing to `pip install`), runs the tests, adds the `finance-budget` and `penny` commands,
and asks whether to:

* start the budget page at login, at **http://127.0.0.1:8766/** (this computer only), and
* sync the folder with GitHub every 10 minutes.

Already have a budget file from another computer? `./setup-mac.sh --budget path/to/budget.db`
copies it in (backing up any budget already there). `./setup-mac.sh --uninstall` removes the
commands and login items and leaves your budget alone.

```bash
finance-budget              # the budget in your terminal
finance-budget web --open   # the budget page in your browser
finance-budget demo         # try it with sample data (a separate file)
penny                       # ask the coach about your money
```

## Keeping computers in sync (code only)

Every copy of this folder (the Mac, a home server) syncs its **code** through GitHub:

```bash
finance-budget sync               # commit your edits, get the latest, send yours
finance-budget sync -m "message"  # with your own commit message
finance-budget sync --status      # what would be synced
```

* Each commit is pushed straight away (`.githooks/post-commit`), and the automatic sync picks up
  what the other computer sent. After new code arrives, the budget page restarts on its own.
* The automatic sync only commits your edits when the tests pass, so a half-finished change waits
  instead of reaching the other computer. If both computers changed the same lines it stops, tells
  you, and loses nothing. Log: `sync.log` in your budget folder.
* **Your data never syncs.** The budget, Penny's memory, bank files and backups live in your budget
  folder, not here. `.gitignore` excludes data files, and `.githooks/pre-commit` refuses to commit
  databases, CSV/OFX/QFX bank files, JSON, logs or personal notes even if you `git add` them by mistake.
* Commits are signed with GitHub's private *noreply* address, not your email.

## How it works (zero-based budgeting)

* **Ready to Assign**: income and starting balances land here. Give every dollar a job
  by assigning it to categories until this reaches zero.
* **Available** = left over from last month + assigned + activity. Positive amounts roll
  forward every month.
* **Overspending**: a negative category resets to zero next month. *Cash* overspending
  (red) is taken out of next month's Ready to Assign. *Credit* overspending (yellow)
  becomes card debt instead.
* **Credit cards**: spending on a card from a funded category moves that money into the
  card's **payment category**, so the money to pay the bill is already set aside.
  Payments (transfers to the card) use it up.
* **Targets**: *set aside X monthly*, *refill up to X*, *have a balance of X*, or
  *have X by a date*, or *percent of income from* a payee (e.g. 30% of every `Stripe`
  deposit into a **Taxes** category, handy for 1099 work). That percent is assigned
  automatically the moment a matching deposit is entered, imported or scheduled; the rest
  goes to Ready to Assign. Progress bars and "underfunded"
  amounts drive auto-assign.
* **Tracking accounts** (house, investments, loans) count toward net worth but not the budget.
* **Age of Money**: average days between when money came in and when it went out
  (first-in, first-out, last 10 outflows).
* **70/20/10 Plan** (press `5`): a visual-only split of monthly income into living
  expenses, savings and debt/giving. Adjust each bucket's percent with ← →; it never
  changes your budget.

## Getting your transactions in (without a bank connection)

1. **Type them in.** Press `n` in any account. Payee and category autocomplete, the
   category is remembered per payee, and amounts accept math (`12.50+8.25`).
2. **Import a file.** Download a CSV, OFX, or QFX from your bank's website, then press `i`
   in an account and pick the file from your Downloads list. It understands the usual bank
   layouts (Chase, Bank of America, Wells Fargo, Capital One, Amex, Citi, Discover…), skips
   balance lines and transactions you already have (safe to import overlapping date ranges),
   and flips signs automatically for card files that list charges as positive numbers.
   * **First import into an account:** you pick the date to start from (it suggests the account's
     starting balance date), so older history in the file isn't pulled in.
   * **Already typed it in?** A transaction you entered yourself (say, your paycheck on payday)
     isn't imported again when the bank's row has the same amount within 5 days. The preview lists
     which ones were matched.
   * **Exact duplicates are dropped.** A row with the same name, date and amount as a transaction
     already in the account is skipped, even if it came from a different file or format. Each existing
     transaction cancels out only one row, so two identical coffees on the same day still both count.
   * **Choose what gets recorded.** Before categories are asked, a checklist shows every new
     transaction. Press `Space` to leave one out (`a` ticks or unticks all), then `Enter` to continue.
   * **Deposits are income.** Money coming into checking/savings goes to **Ready to Assign**, so
     it's more money for you to assign. The preview shows how much is being added. The one exception is
     a payee whose deposits you put in a category before (say, a refund you filed under Groceries):
     those go back to that category.
   Each spending transaction gets a category, in this order:
   * the category you used last time for that payee (`STARBUCKS STORE 12345` matches an
     earlier `Starbucks Store 678`);
   * a category whose name is in the description (`UBER *TRIP` → **Uber**, `MINT MOBILE` → **Mint Mobile**);
   * anything else pops up one at a time with its name and amount for you to pick a category
     (type to search). Your answer also covers other transactions from the same payee in
     the file, and is remembered for next time. A preview shows everything before it's saved.

   `finance-budget import` from the shell does the same matching but leaves unmatched transactions
   as *Needs a category* instead of asking.
3. **Scheduled.** Recurring bills and paychecks are entered automatically when they're due.
4. **From the shell:**
   ```bash
   finance-budget add 4.50 -a Checking -p Starbucks -c "Dining Out"
   finance-budget add 2400 -a Checking -p Payroll --inflow
   finance-budget import ~/Downloads/statement.csv -a Checking   # --since 2026-10-01 to skip older rows
   finance-budget status          # Ready to Assign, balances, overspending
   finance-budget export ~/budget.csv
   ```

Then **reconcile** (`R` in an account) against your bank's balance now and then.

## Penny, your AI budget coach

`penny` is a chat assistant for your budget, styled after the Claude Code CLI. It runs
entirely on your machine through [Ollama](https://ollama.com), so your numbers never leave it.

```bash
ollama pull qwen2.5:3b     # once (setup-mac.sh then builds the tuned `penny-advisor` model)
penny                      # chat about your budget
penny --demo               # chat about the demo budget
penny -p "how much did I spend on dining out last month?"   # one answer, then exit
```

* **Sees your budget, never changes it.** Penny reads Ready to Assign, accounts, categories,
  targets, transactions and scheduled bills. When you should act, it tells you which keys to
  press in `finance-budget`.
* **Remembers your goals.** Tell it "I want $5,000 for a car by June" and it saves the goal
  (`/goals` lists them). Goals and every chat are kept in Penny's own SQLite file,
  `penny-<budget>.db` next to your budget file, and Penny starts each chat knowing how the last one ended.
* **Coaches by your budgeting system.** `/system` picks the method Penny keeps every answer
  aligned with: zero-based budgeting (default), `50-30-20`, `70-20-10` (uses your percents from the
  `5` plan screen), `80-20` (pay yourself first), `envelope`, or `baby-steps` (Dave Ramsey). Or
  write your own: `/system custom 60% bills, 25% savings, 15% fun; no credit cards`. You can
  also just tell Penny "I want to follow the 50/30/20 rule". The choice is saved in `penny-<budget>.db`.
* **Reads your notes.** Keep your rules or goals in a text file and point Penny at it:
  `/system file ~/notes/budget-rules.md` makes the file your custom system (named after the file),
  and `/goals file ~/notes/goals.txt` has Penny read the notes and save each goal it finds. In any
  message you can also mention a file with `@`, e.g. `set up my system from @~/notes/plan.md`.
  Up to 4,000 characters are read; run the command again after editing the file.
* **Does the math with tools, not guesses.** Spending reports, transaction search, category
  history, a calculator, goal plans ("how much per month, and does it fit?") and debt payoff
  with interest.
* **Commands:** `/status`, `/goals`, `/system`, `/context` (exactly what Penny knows), `/clear`,
  `/model <name>`, `/help`. `Ctrl-C` interrupts a reply; press it twice to quit.

The coaching style lives in `finance_budget/advisor/persona.md`. Edit it, then run
`penny --setup` to rebuild `penny-advisor` (qwen2.5:3b with a low temperature and an 8k context).
Use another model with `penny -m llama3.2:3b` or `PENNY_MODEL=…`. A 3B model can still make
mistakes, so check anything important against the budget itself.

## Keys

Press `?` in the app for the full list, or `:` for a searchable command palette.

| Where     | Keys |
|-----------|------|
| Anywhere  | `1` budget · `2` reports · `3` all accounts · `4` scheduled · `Tab` sidebar · `Ctrl-G` go to account · `u`/`U` undo/redo · `q` quit |
| Budget    | `Enter` assign (`+50`/`-20` adjusts) · `Tab` save & next · `←/→` month · `m` move money · `t` target · `A` auto-assign · `n`/`N` new category/group · `J`/`K` reorder · `Space` collapse |
| Accounts  | `n` new · `e` edit · `y` duplicate · `d` delete · `c` cleared · `R` reconcile · `/` filter · `i` import |
| Forms     | `Tab`/`↑↓` fields · `Enter` save · `Esc` cancel · `←/→` change choice · dates: `t`, `y`, `+3`, `15`, `10/3` |

## Your data

* Default file: `~/Library/Application Support/Finance Budget/budget.db` on a Mac,
  `~/.local/share/finance-budget/budget.db` on Linux. Override with `finance-budget -f FILE`,
  `FINANCE_BUDGET_FILE`, or `FINANCE_BUDGET_DATA` (a folder). Use separate files for separate budgets.
* **Automatic backups**: the first time you open the app each day, a copy is saved to
  `backups/budget-YYYY-MM-DD.db` next to your budget file (the last 14 days are kept).
  To restore one, copy it over `budget.db` while the app is closed.
* Every change is saved immediately. Undo/redo covers the current session and only touches
  budget data: collapsed groups, the 70/20/10 plan, name and currency are left alone.
* Budget name and currency symbol: `:` → *Budget settings*.

## Development

```bash
python3 -m unittest discover -s tests
```

Python 3.9+ standard library only (the Mac's built-in Python works). `finance_budget/server.py` serves
the web page (`static/`) and its API through the same engine (`webapi.py`) the terminal uses.

`finance_budget/model.py` holds the storage and budget engine, `importer.py` handles CSV/OFX
in and out, `tui/` contains the curses interface, and `advisor/` is Penny (`tools.py` what the
model can see and call, `llm.py` the Ollama client, `ui.py` the terminal look).
