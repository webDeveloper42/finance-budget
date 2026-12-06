# Finance Budget

Finance Budget helps you plan your money. It runs on your own computer.

- It has no account to sign up for.
- It does not connect to your bank.
- It does not send your money info to the internet.

You can use it in three ways:

1. **In the Terminal**, by typing `finance-budget`
2. **In your web browser**, as a web page
3. **With Penny**, a helper you can chat with about your money

Your budget is saved in one file on your computer. That file is kept **outside** this folder,
so it is never uploaded to GitHub.

---

## 1. Install it on a Mac

Open the **Terminal** app. Copy and paste these three lines, one at a time:

```bash
git clone git@github.com:webDeveloper42/finance-budget.git ~/finance-budget
cd ~/finance-budget
./setup-mac.sh
```

The setup does these things for you:

- It checks that your Mac has everything the app needs, and installs anything missing.
- It checks that the app works.
- It adds two commands: `finance-budget` and `penny`.

Then it asks you two questions. Type **y** for yes or **n** for no:

- **Open the budget page every time you log in?** If you say yes, the page is always at
  **http://127.0.0.1:8766/**. Only your own computer can open it.
- **Sync with GitHub every 10 minutes?** "Sync" means your code changes are sent to GitHub
  and new changes are brought back. Your budget itself is never sent.

### Bring your budget from another computer

If you already have a budget file (called `budget.db`), you can add it during setup:

```bash
./setup-mac.sh --budget path/to/budget.db
```

If there was already a budget on this Mac, it saves a copy of that one first, so nothing is lost.

### Remove it

```bash
./setup-mac.sh --uninstall
```

This removes the commands and stops the app from opening at login. **Your budget is not deleted.**

---

## 2. Use it

| Type this | What it does |
|---|---|
| `finance-budget` | Opens your budget in the Terminal |
| `finance-budget web --open` | Opens your budget in your web browser |
| `finance-budget demo` | Opens a practice budget with fake numbers, so you can try things safely |
| `penny` | Opens Penny so you can ask questions about your money |

---

## 3. How the budget works

The big idea is simple: **give every dollar a job.**

- **Ready to Assign** is money you have but have not planned yet. When you get paid,
  the money goes here.
- **Assign** means you move that money into a group, like Rent, Food or Savings.
  Keep going until Ready to Assign is **$0**. Then every dollar has a job.
- **Available** is how much is left in a group to spend.
  Money you don't spend stays there and moves into next month.
- **Overspending** means you spent more than you planned in a group, so it shows a minus amount.
  - Red means you overspent with cash or debit. That amount is taken from next month's money.
  - Yellow means you overspent with a credit card. That amount becomes card debt.
- **Credit cards:** when you buy something with a card, the app sets that money aside to pay
  the card bill, so the money is ready when the bill comes.
- **Targets** are goals for a group. Some examples:
  - "Save $50 every month"
  - "Have $1,000 by June"
  - "Put 30% of every paycheck from one company into Taxes"
- **Tracking accounts** are things like a house, investments or loans. They count toward
  how much you own (your net worth), but you don't budget with them.
- **Age of Money** is about how many days old your money is when you spend it.
  A bigger number is better. It means you are living on money you got earlier, not today's paycheck.
- **70/20/10 Plan** (press `5`) shows your income split three ways: 70% for living costs,
  20% for savings, 10% for debt or giving. It is just a picture. It does not change your budget.

---

## 4. Add your spending

You have four ways to add what you spend or earn.

### Type it in

In any account, press `n`. Type the amount, who you paid, and the group.
The app remembers the group for each store. You can even type math, like `12.50+8.25`.

### Bring in a file from your bank

1. Go to your bank's website and download your transactions. Pick the **CSV**, **OFX**
   or **QFX** file type.
2. In the app, open the account and press `i`. Pick the file.
3. Look over the list. Press `Space` to skip one, or `a` to select or unselect all. Then press `Enter`.

The app is careful with your files:

- **It doesn't add the same purchase twice,** even if you bring in the same file again.
- **It doesn't copy something you already typed in** (it matches the amount within 5 days).
- **It asks where to start** the first time, so old history doesn't flood in.
- **It picks a group for you** when it can. For example, it uses the group you picked last time
  for that store. If it can't tell, it asks you, and remembers your answer for next time.
- **Money coming in goes to Ready to Assign,** so you can give it a job.

### Bills that repeat

Set up bills or paychecks that happen again and again (like rent every month).
The app adds them by itself on the day they are due.

### Quick commands

```bash
finance-budget add 4.50 -a Checking -p Starbucks -c "Dining Out"   # spent $4.50
finance-budget add 2400 -a Checking -p Payroll --inflow            # got paid $2,400
finance-budget import ~/Downloads/statement.csv -a Checking        # bring in a bank file
finance-budget status                                              # quick look at your money
finance-budget export ~/budget.csv                                 # save everything to a file
```

**Tip:** Every so often, press `R` in an account to **reconcile**. That means checking that
the app's balance matches your real bank balance.

---

## 5. Penny, your money helper

Penny is a chat helper. You ask questions in plain words, like:

> "How much did I spend on food last month?"
> "Can I afford a $500 trip in March?"

Penny runs **on your computer only**, so your numbers stay private.

### Get Penny ready (one time)

1. Install **Ollama** from https://ollama.com (this is what lets Penny think).
2. Run `./setup-mac.sh` again. It downloads Penny's brain (about 2 GB).

### Talk to Penny

```bash
penny                                    # start chatting
penny --demo                             # chat about the practice budget
penny -p "how much did I spend on food?" # ask one question and get one answer
```

### What Penny can do

- **Read your budget.** Penny can look but **can't change anything.**
  It tells you which keys to press if you should make a change.
- **Remember your goals.** Say "I want $5,000 for a car by June" and Penny saves it.
  Type `/goals` to see your goals.
- **Follow your budget style.** Type `/system` to pick one, such as `50-30-20`,
  `envelope` or `baby-steps`. You can also write your own rules:
  `/system custom 60% bills, 25% savings, 15% fun`
- **Read your notes.** If you keep your money rules in a text file, Penny can read it:
  - `/system file ~/notes/my-rules.txt` makes Penny follow those rules
  - `/goals file ~/notes/goals.txt` makes Penny save the goals it finds in the file
- **Do the math for you,** so the numbers are correct.

### Penny's commands

| Type | What it does |
|---|---|
| `/status` | Quick look at your money |
| `/goals` | See your saved goals |
| `/system` | See or change your budget style |
| `/context` | See everything Penny knows right now |
| `/clear` | Start a fresh chat |
| `/help` | See all commands |
| `Ctrl-C` | Stop Penny's answer. Press it twice to quit. |

**Note:** Penny can make mistakes. Check anything important in your budget yourself.

---

## 6. Keyboard keys (Terminal version)

Press `?` in the app to see every key. Press `:` to search for anything you want to do.

| Where | Key | What it does |
|---|---|---|
| Anywhere | `1` `2` `3` `4` | Go to Budget, Reports, All Accounts or Bills that repeat |
| Anywhere | `u` / `U` | Undo / Redo |
| Anywhere | `q` | Quit |
| Budget | `Enter` | Assign money to a group (you can type `+50` or `-20`) |
| Budget | `←` `→` | Go to the last or next month |
| Budget | `m` | Move money from one group to another |
| Budget | `t` | Set a target (goal) |
| Budget | `A` | Fill all your targets for you |
| Budget | `n` / `N` | Add a new group / a new heading to hold groups |
| Accounts | `n` | Add a new purchase or payment |
| Accounts | `e` / `d` | Edit / Delete |
| Accounts | `i` | Bring in a bank file |
| Accounts | `R` | Check the balance against your bank (reconcile) |
| Forms | `Enter` / `Esc` | Save / Cancel |

---

## 7. Your data and backups

**Where your budget is saved:**

- On a Mac: `~/Library/Application Support/Finance Budget/budget.db`
- On Linux: `~/.local/share/finance-budget/budget.db`

**Changes save right away.** You never need to press save.

**Backups happen by themselves.** The first time you open the app each day, it saves a copy
in a `backups` folder next to your budget. It keeps the last 14 days.
To go back to an old copy, close the app first. Then copy the backup over `budget.db`.

**To change the budget's name or money sign** (like $ or €), press `:` and pick *Budget settings*.

---

## 8. Keeping two computers in step

You can use this app on more than one computer, like your Mac and a home server.
GitHub keeps the **code** the same on all of them.

| Type this | What it does |
|---|---|
| `finance-budget sync` | Send your changes to GitHub and get the newest code |
| `finance-budget sync -m "what I changed"` | The same, with a short note about your change |
| `finance-budget sync --status` | See what would be synced |

What you should know:

- **Your budget never goes to GitHub.** Only the app's code does. Your money info,
  Penny's memory, bank files and backups all stay on your computer.
- **The app blocks mistakes.** If you try to upload a budget or bank file by accident, it says no.
- **Broken changes wait.** The automatic sync only sends your change after the app's
  checks pass. So a half-done change won't reach your other computer.
- **If both computers changed the same thing,** the sync stops and tells you. Nothing is lost.
- **Your email stays private.** Uploads use a private GitHub address, not your email.
- A record of each sync is saved in `sync.log`, next to your budget.

---

## For developers

Run the checks (tests):

```bash
python3 -m unittest discover -s tests
```

- The app uses only Python 3.9 or newer, with nothing extra to install.
- `finance_budget/model.py` saves the budget and does the budget math.
- `finance_budget/importer.py` reads and writes bank files.
- `finance_budget/server.py` runs the web page. The page's files are in `finance_budget/static/`.
- `finance_budget/webapi.py` connects the web page to the budget math.
- `finance_budget/tui/` is the Terminal version.
- `finance_budget/advisor/` is Penny. You can change how Penny talks in `persona.md`,
  then run `penny --setup` to update Penny.
