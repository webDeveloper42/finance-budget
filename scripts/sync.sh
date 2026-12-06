#!/usr/bin/env bash
# Keeps this copy of Finance Budget and GitHub in step. Code only: your budget lives outside
# the app folder and .gitignore plus the pre-commit hook refuse data files.
#
#   finance-budget sync              save your changes (if any), get the latest, send yours
#   finance-budget sync -m "note"    same, with your own commit message
#   finance-budget sync --auto       what the timer runs: quiet, logs to the data folder, and only
#                                    commits your edits when the tests pass (so a half-finished
#                                    change never reaches your other computer)
#   finance-budget sync --status     show what would be synced
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
AUTO=0; MSG=""; STATUS=0
while [ $# -gt 0 ]; do
  case "$1" in
    --auto) AUTO=1 ;;
    --status) STATUS=1 ;;
    -m|--message) shift; MSG="${1:-}" ;;
    -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

PY="${FINANCE_BUDGET_PYTHON:-python3}"
# Same folder as finance_budget.model.data_dir(), worked out here so a broken edit can't move the log.
if [ -n "${FINANCE_BUDGET_DATA:-}" ]; then DATA="$FINANCE_BUDGET_DATA"
elif [ "$(uname -s)" = Darwin ]; then DATA="$HOME/Library/Application Support/Finance Budget"
else DATA="${XDG_DATA_HOME:-$HOME/.local/share}/finance-budget"; fi
mkdir -p "$DATA" 2>/dev/null
LOG="$DATA/sync.log"
say() { if [ "$AUTO" = 1 ]; then printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M')" "$*" >>"$LOG"; else printf '  %s\n' "$*"; fi; }
fail() { say "✗ $*"; [ "$AUTO" = 1 ] && notify "$*"; exit 1; }
notify() {  # a quiet heads-up on the Mac when the automatic sync needs you
  if [ "$(uname -s)" = Darwin ] && command -v osascript >/dev/null 2>&1; then
    osascript -e "display notification \"$1\" with title \"Finance Budget sync\"" >/dev/null 2>&1 || true
  fi
}

git rev-parse --is-inside-work-tree >/dev/null 2>&1 || fail "$ROOT isn't a git folder. Clone it from GitHub instead."
git remote get-url origin >/dev/null 2>&1 || fail "No 'origin' remote. Run: git remote add origin git@github.com:webDeveloper42/finance-budget.git"
BRANCH=main

if [ "$STATUS" = 1 ]; then
  git fetch -q origin 2>/dev/null || say "(couldn't reach GitHub)"
  git status -sb; exit 0
fi

# One sync at a time (the timer and you could start one together).
LOCK="$ROOT/.git/finance-budget-sync.lock"
if ! mkdir "$LOCK" 2>/dev/null; then
  if [ -n "$(find "$LOCK" -maxdepth 0 -mmin +10 2>/dev/null)" ]; then rm -rf "$LOCK"; mkdir "$LOCK" || exit 0
  else say "Another sync is running."; exit 0; fi
fi
trap 'rm -rf "$LOCK"' EXIT
export FINANCE_BUDGET_SYNCING=1

# Never sync in the middle of a merge/rebase someone (you) is doing by hand.
if [ -d .git/rebase-merge ] || [ -d .git/rebase-apply ] || [ -f .git/MERGE_HEAD ]; then
  fail "A merge or rebase is in progress in $ROOT. Finish it (or git rebase --abort), then sync again."
fi

where="server"; [ "$(uname -s)" = Darwin ] && where="Mac"
before="$(git rev-parse HEAD 2>/dev/null || echo none)"

# 1. Commit your edits.
if [ -n "$(git status --porcelain)" ]; then
  if [ "$AUTO" = 1 ] && ! "$PY" -m unittest discover -s tests >/dev/null 2>&1; then
    say "Your edits aren't committed yet: the tests fail right now, so they wait for the next run."
  else
    git add -A
    if git commit -q -m "${MSG:-Update from the $where ($(date '+%Y-%m-%d %H:%M'))}"; then
      say "✓ Committed your changes"
    else
      git reset -q
      fail "The commit was refused (see above). Nothing was sent."
    fi
  fi
fi

# 2. Get what the other computer sent, putting your commits on top.
if ! git fetch -q origin 2>/dev/null; then
  say "Couldn't reach GitHub (offline?). Your changes are saved here and go up next time."; exit 0
fi
if git rev-parse -q --verify "origin/$BRANCH" >/dev/null; then
  if ! git rebase -q --autostash "origin/$BRANCH" >/dev/null 2>&1; then
    git rebase --abort >/dev/null 2>&1
    fail "Your changes and GitHub's touch the same lines. Nothing was lost. In $ROOT run: git pull --rebase, fix the files it names, then finance-budget sync."
  fi
fi

# 3. Send yours.
if [ -n "$(git log "origin/$BRANCH..HEAD" --oneline 2>/dev/null || git log --oneline -1)" ]; then
  git push -q origin "HEAD:$BRANCH" 2>/dev/null || fail "GitHub refused the push. Try finance-budget sync again in a minute."
  say "✓ Sent to GitHub"
fi

after="$(git rev-parse HEAD)"
if [ "$before" != "$after" ]; then
  # New code arrived: let this computer reload it (a local, untracked hook; setup writes one).
  if [ -x .git/finance-budget-after-update ]; then .git/finance-budget-after-update >/dev/null 2>&1 || true; fi
  say "✓ Up to date ($(git log -1 --format=%h))"
else
  say "✓ Already up to date"
fi
exit 0
