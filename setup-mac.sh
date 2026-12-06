#!/usr/bin/env bash
# Sets up Finance Budget on a Mac: checks Python 3 and git, runs the tests, adds the
# `finance-budget` and `penny` commands, and (if you say yes) starts the budget page at login
# and keeps this folder in sync with GitHub automatically.
#
#   ./setup-mac.sh                    interactive setup
#   ./setup-mac.sh --yes              say yes to everything
#   ./setup-mac.sh --budget FILE      also copy an existing budget.db in (yours is backed up first)
#   ./setup-mac.sh --uninstall        remove the commands and login items (your budget stays)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
YES=0; UNINSTALL=0; IMPORT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) YES=1 ;;
    --uninstall) UNINSTALL=1 ;;
    --budget) shift; IMPORT="${1:-}"; [ -n "$IMPORT" ] || { echo "--budget needs a file" >&2; exit 2; } ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '  \033[31m✗\033[0m %s\n' "$*" >&2; exit 1; }
ask()  { # ask "question" → 0 for yes
  [ "$YES" = 1 ] && return 0
  local reply; read -r -p "  $1 [y/N] " reply </dev/tty || return 1
  [[ "$reply" =~ ^[Yy] ]]
}

WEB_LABEL="com.financebudget.web"
SYNC_LABEL="com.financebudget.sync"
AGENTS="$HOME/Library/LaunchAgents"
WEB_PLIST="$AGENTS/$WEB_LABEL.plist"
SYNC_PLIST="$AGENTS/$SYNC_LABEL.plist"
PORT="${FINANCE_BUDGET_PORT:-8766}"
DATA="$HOME/Library/Application Support/Finance Budget"
UID_NUM="$(id -u)"

unload() { launchctl bootout "gui/$UID_NUM" "$1" 2>/dev/null || true; }

if [ "$UNINSTALL" = 1 ]; then
  bold "Removing Finance Budget's commands and login items"
  for plist in "$WEB_PLIST" "$SYNC_PLIST"; do
    if [ -f "$plist" ]; then unload "$plist"; rm -f "$plist"; ok "Removed $(basename "$plist")"; fi
  done
  for name in finance-budget penny; do
    for link in /opt/homebrew/bin/$name /usr/local/bin/$name "$HOME/.local/bin/$name"; do
      if [ -L "$link" ] && [ "$(readlink "$link")" = "$ROOT/bin/$name" ]; then rm -f "$link"; ok "Removed $link"; fi
    done
  done
  rm -f "$ROOT/.git/finance-budget-after-update"
  echo "  Your budget was left where it is: $DATA"
  exit 0
fi

[ "$(uname -s)" = "Darwin" ] || warn "This script is written for macOS. Carrying on anyway."
bold "Setting up Finance Budget in $ROOT"

# ── 1. Python 3.9 or newer (the whole app uses only its standard library) ──
python_ok() { "$1" -c 'import sys, sqlite3, curses; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; }
PY=""
for candidate in /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  if [ -x "$candidate" ] && python_ok "$candidate"; then PY="$candidate"; break; fi
done
if [ -z "$PY" ]; then
  # /usr/bin/python3 is a stub until Apple's Command Line Tools are installed, and running it opens an installer.
  if xcode-select -p >/dev/null 2>&1 && python_ok /usr/bin/python3; then
    PY=/usr/bin/python3
  elif command -v brew >/dev/null 2>&1; then
    echo "  Installing Python with Homebrew…"; brew install python; PY="$(brew --prefix)/bin/python3"
  else
    warn "Python 3 and git come with Apple's Command Line Tools."
    xcode-select --install 2>/dev/null || true
    die "Finish the Command Line Tools install in the window that opened, then run ./setup-mac.sh again."
  fi
fi
ok "Python: $("$PY" --version 2>&1) ($PY)"

# ── 2. git, linked to GitHub, with the hooks that keep your data out of it ──
command -v git >/dev/null 2>&1 || die "git is missing. Run: xcode-select --install, then ./setup-mac.sh again."
if [ ! -d .git ]; then
  git init -q -b main
  git remote add origin git@github.com:webDeveloper42/finance-budget.git
  git fetch -q origin && git reset -q "origin/main" || warn "Couldn't reach GitHub yet; sync will connect later."
fi
git config core.hooksPath .githooks
chmod +x .githooks/* scripts/*.sh bin/*
# Commits are public: sign them with GitHub's private "noreply" address, not your own email.
if [ -z "$(git config --local user.email || true)" ]; then
  git config user.name "webDeveloper42"
  git config user.email "73297520+webDeveloper42@users.noreply.github.com"
fi
if git ls-remote -q origin >/dev/null 2>&1; then
  ok "GitHub: $(git remote get-url origin) (reachable)"
else
  warn "Can't reach $(git remote get-url origin) yet. Add your SSH key to GitHub (or sign in for HTTPS); sync will work once it does."
fi

# ── 3. Make sure it works ──
echo "  Running the tests…"
TESTLOG="$(mktemp "${TMPDIR:-/tmp}/finance-budget-tests.XXXXXX")"
if "$PY" -m unittest discover -s tests >"$TESTLOG" 2>&1; then
  ok "Tests passed"; rm -f "$TESTLOG"
else
  tail -20 "$TESTLOG"
  die "Some tests failed (full log: $TESTLOG)."
fi

# ── 4. The `finance-budget` and `penny` commands ──
LINKDIR=""
for dir in /opt/homebrew/bin /usr/local/bin; do
  if [ -d "$dir" ] && [ -w "$dir" ]; then LINKDIR="$dir"; break; fi
done
if [ -z "$LINKDIR" ]; then
  LINKDIR="$HOME/.local/bin"; mkdir -p "$LINKDIR"
  RC="$HOME/.zshrc"; [ "${SHELL##*/}" = "bash" ] && RC="$HOME/.bash_profile"
  if ! grep -qs '.local/bin' "$RC"; then
    printf '\n# Finance Budget\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$RC"
    warn "Added ~/.local/bin to your PATH in $RC. Open a new Terminal window for it to take effect."
  fi
fi
for name in finance-budget penny; do ln -sf "$ROOT/bin/$name" "$LINKDIR/$name"; done
ok "Commands installed in $LINKDIR: finance-budget, penny"

# ── 5. Your budget's folder (outside the app, so it can never reach GitHub) ──
mkdir -p "$DATA"; chmod 700 "$DATA"
if [ -n "$IMPORT" ]; then
  [ -f "$IMPORT" ] || die "No such file: $IMPORT"
  "$PY" -c 'import sqlite3, sys; c = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True); c.execute("SELECT 1 FROM accounts LIMIT 1")' "$IMPORT" 2>/dev/null \
    || die "$IMPORT doesn't look like a Finance Budget file."
  if [ -f "$DATA/budget.db" ]; then
    keep="$DATA/budget-before-import-$(date +%Y%m%d-%H%M%S).db"; cp -p "$DATA/budget.db" "$keep"; ok "Your old budget was kept as $(basename "$keep")"
  fi
  cp "$IMPORT" "$DATA/budget.db"; chmod 600 "$DATA/budget.db"
  ok "Copied in your budget from $IMPORT"
fi
ok "Your budget lives in: $DATA"

xml() { local s="${1//&/&amp;}"; s="${s//</&lt;}"; printf '%s' "${s//>/&gt;}"; }
write_plist() { # write_plist FILE LABEL EXTRA_XML ARG…
  local file="$1" label="$2" extra="$3" args="" a; shift 3
  for a in "$@"; do args="$args<string>$(xml "$a")</string>"; done
  mkdir -p "$AGENTS" "$HOME/Library/Logs"
  cat > "$file" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key><array>$args</array>
  <key>WorkingDirectory</key><string>$(xml "$ROOT")</string>
  <key>EnvironmentVariables</key><dict>
    <key>FINANCE_BUDGET_PYTHON</key><string>$PY</string>
    <key>PATH</key><string>$(dirname "$PY"):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
  </dict>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/FinanceBudget.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/FinanceBudget.log</string>
$extra
</dict>
</plist>
PLIST
  unload "$file"
  launchctl bootstrap "gui/$UID_NUM" "$file"
}

# ── 6. The budget page, always there at http://127.0.0.1:$PORT/ ──
if [ "$(uname -s)" = Darwin ] && ask "Start the budget page automatically when you log in (http://127.0.0.1:$PORT/)?"; then
  write_plist "$WEB_PLIST" "$WEB_LABEL" "  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>" "$PY" -m finance_budget web --port "$PORT"
  ok "Budget page starts at login: http://127.0.0.1:$PORT/"
  # After sync brings in new code, restart the page so it runs the new version.
  printf '#!/usr/bin/env bash\nlaunchctl kickstart -k "gui/%s/%s" >/dev/null 2>&1 || true\n' "$UID_NUM" "$WEB_LABEL" > .git/finance-budget-after-update
  chmod +x .git/finance-budget-after-update
else
  echo "  Start it any time with: finance-budget web --open"
fi

# ── 7. Automatic GitHub sync ──
if [ "$(uname -s)" = Darwin ] && ask "Sync this folder with GitHub automatically every 10 minutes (code only, never your budget)?"; then
  write_plist "$SYNC_PLIST" "$SYNC_LABEL" "  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>600</integer>" /bin/bash "$ROOT/scripts/sync.sh" --auto
  ok "Auto-sync on (log: $DATA/sync.log). Sync by hand any time: finance-budget sync"
else
  echo "  Sync by hand any time with: finance-budget sync"
fi

# ── 8. Penny, the offline AI coach (optional; needs Ollama) ──
if command -v ollama >/dev/null 2>&1 && ollama list >/dev/null 2>&1; then
  if ollama list | grep -q '^qwen2.5:3b'; then
    FINANCE_BUDGET_PYTHON="$PY" "$ROOT/bin/penny" --setup >/dev/null 2>&1 && ok "Penny is ready: penny" || warn "Penny will use qwen2.5:3b directly."
  elif ask "Download Penny's AI model (qwen2.5:3b, about 2 GB)?"; then
    ollama pull qwen2.5:3b && FINANCE_BUDGET_PYTHON="$PY" "$ROOT/bin/penny" --setup >/dev/null 2>&1 && ok "Penny is ready: penny"
  fi
else
  echo "  Penny (the AI coach) is optional: install Ollama from https://ollama.com, then run ./setup-mac.sh again."
fi

echo
bold "Done."
echo "  finance-budget            the budget in your terminal"
echo "  finance-budget web --open the budget page in your browser"
echo "  finance-budget sync       send your code changes to GitHub and get the latest"
echo "  penny                     ask the coach about your money"
