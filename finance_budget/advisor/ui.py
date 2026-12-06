"""Terminal look and feel, modeled on the Claude Code CLI: a welcome card, a ruled prompt,
⏺ bullets for replies and tool calls, ⎿ results, and a twinkling spinner while it thinks."""
from __future__ import annotations

import os
import random
import re
import shutil
import sys
import threading
import time
import unicodedata

TTY = sys.stdout.isatty() and os.environ.get("TERM") != "dumb"
COLOR = TTY and not os.environ.get("NO_COLOR")
TRUECOLOR = os.environ.get("COLORTERM") in ("truecolor", "24bit") or "kitty" in os.environ.get("TERM", "")


def _rgb(r, g, b, fallback):
    if not COLOR:
        return ""
    return f"\033[38;2;{r};{g};{b}m" if TRUECOLOR else f"\033[38;5;{fallback}m"


ACCENT = _rgb(215, 135, 95, 173)    # copper, Penny's "Claude orange"
GREEN = _rgb(78, 186, 101, 71)
RED = _rgb(255, 107, 128, 204)
YELLOW = _rgb(255, 193, 7, 214)
BLUE = _rgb(130, 170, 255, 111)
GRAY = _rgb(153, 153, 153, 246)
DIM = "\033[2m" if COLOR else ""
BOLD = "\033[1m" if COLOR else ""
ITAL = "\033[3m" if COLOR else ""
RESET = "\033[0m" if COLOR else ""
ANSI = re.compile(r"\033\[[0-9;]*m")


def cols() -> int:
    return max(40, min(shutil.get_terminal_size((100, 24)).columns, 160))


def vlen(s: str) -> int:
    """Visible width: no ANSI codes, wide characters count twice."""
    s = ANSI.sub("", s)
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 0 if unicodedata.combining(ch) else 1
               for ch in s)


def out(s: str = "", end: str = "\n"):
    sys.stdout.write(s + end)
    sys.stdout.flush()


# ── welcome card ─────────────────────────────────────────────────────────

def welcome(budget_name: str, budget_path: str, model: str, goals: int, system: str = ""):
    w = min(cols() - 2, 66)
    home = os.path.expanduser("~")
    path = budget_path.replace(home, "~", 1) if budget_path.startswith(home) else budget_path

    def row(text=""):
        pad = w - 2 - vlen(text)
        return f"{ACCENT}│{RESET} {text}{' ' * max(0, pad - 1)}{ACCENT}│{RESET}"

    out(f"{ACCENT}╭{'─' * (w - 2)}╮{RESET}")
    out(row(f"{ACCENT}✻{RESET} Welcome to {BOLD}Penny{RESET}, your budget coach!"))
    out(row())
    out(row(f"  {GRAY}{ITAL}/help for help, /status for your budget{RESET}"))
    out(row())
    out(row(f"  {GRAY}budget: {budget_name} · {path}{RESET}"[: 400]))
    out(row(f"  {GRAY}model:  {model} · runs offline on Ollama{RESET}"))
    out(row(f"  {GRAY}goals:  {goals} saved{RESET}"))
    if system:
        out(row(f"  {GRAY}system: {system} · /system to change{RESET}"[: 400]))
    out(f"{ACCENT}╰{'─' * (w - 2)}╯{RESET}")
    out()
    out(f" {GRAY}Tips for getting started:{RESET}")
    out()
    out(f" {GRAY}1. Ask about your money: \"Where did my money go this month?\"{RESET}")
    out(f" {GRAY}2. Tell Penny a goal: \"I want $5,000 saved for a car by next summer\"{RESET}")
    out(f" {GRAY}3. Plan ahead: \"How long to pay off $3,200 at 24% paying $200 a month?\"{RESET}")
    out(f" {GRAY}4. Penny only reads your budget. Make changes in {RESET}{BOLD}finance-budget{RESET}")
    out()


# ── prompt ───────────────────────────────────────────────────────────────

def _rl(s):
    """Wrap ANSI codes so readline doesn't count them toward the prompt width."""
    return ANSI.sub(lambda m: "\001" + m.group(0) + "\002", s)


def prompt(footer_left: str, footer_right: str) -> str:
    """Claude Code style input: a rule above and below the line you type on, hints beneath.

    Raises EOFError / KeyboardInterrupt like input().
    """
    if not TTY:
        return input("> ")
    w = cols()
    rule = f"{GRAY}{'─' * w}{RESET}"
    gap = w - 2 - vlen(footer_left) - vlen(footer_right)
    foot = f"  {GRAY}{footer_left}{' ' * max(1, gap)}{footer_right}{RESET}"
    out(rule)
    out()
    out(rule)
    out(foot, end="")
    sys.stdout.write("\033[2A\r")       # back up to the empty line between the rules
    sys.stdout.flush()
    p = f"{GRAY}>{RESET} "
    try:
        text = input(_rl(p))
    except (KeyboardInterrupt, EOFError):
        sys.stdout.write("\r\033[1A\033[J")     # drop the whole box, including the ^C
        sys.stdout.flush()
        raise
    # Erase the input box and echo what was sent, the way Claude Code leaves it in the scrollback.
    lines = max(1, -(-(2 + vlen(text)) // w))
    sys.stdout.write(f"\033[{lines + 1}A\r\033[J")
    sys.stdout.flush()
    if text.strip():
        echo(text)
    return text


def echo(text: str):
    first = True
    for line in text.splitlines() or [""]:
        out(f"{GRAY}{'>' if first else ' '} {line}{RESET}")
        first = False
    out()


# ── spinner ──────────────────────────────────────────────────────────────

VERBS = ["Budgeting", "Tallying", "Crunching", "Reconciling", "Balancing", "Compounding", "Auditing",
         "Penny-pinching", "Forecasting", "Allocating", "Amortizing", "Saving", "Counting", "Ledgering"]
GLYPHS = "·✢✳✶✻✽✻✶✳✢"


class Spinner:
    def __init__(self):
        self._stop = threading.Event()
        self._t = None
        self.lock = threading.Lock()
        self.verb = random.choice(VERBS)
        self.start_time = 0.0

    def start(self, verb: str | None = None):
        if not TTY or self._t:
            return
        self.verb = verb or random.choice(VERBS)
        self.start_time = time.time()
        self._stop.clear()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self):
        i = 0
        while not self._stop.is_set():
            secs = int(time.time() - self.start_time)
            g = GLYPHS[i % len(GLYPHS)]
            line = f"{ACCENT}{g} {self.verb}…{RESET} {GRAY}({secs}s · {BOLD}ctrl+c{RESET}{GRAY} to interrupt){RESET}"
            with self.lock:
                sys.stdout.write("\r\033[K" + line)
                sys.stdout.flush()
            i += 1
            self._stop.wait(0.12)

    def stop(self):
        if not self._t:
            return
        self._stop.set()
        self._t.join()
        self._t = None
        sys.stdout.write("\r\033[K")
        sys.stdout.flush()


# ── tool calls ───────────────────────────────────────────────────────────

def _arg(v):
    if isinstance(v, str):
        return f'"{v}"'
    return str(v)


def tool_call(label: str, args: dict):
    a = ", ".join(f"{k}: {_arg(v)}" for k, v in (args or {}).items() if v not in (None, ""))
    s = f"{GREEN}⏺{RESET} {BOLD}{label}{RESET}" + (f"({a})" if a else "")
    out(_clip(s, cols()))


def tool_result(summary: str, error: bool = False):
    color = RED if error else GRAY
    out(_clip(f"  {GRAY}⎿{RESET}  {color}{summary}{RESET}", cols()))
    out()


def notice(text: str, color: str = GRAY):
    out(f"  {GRAY}⎿{RESET}  {color}{text}{RESET}")
    out()


def error(text: str):
    out(f"{RED}⏺{RESET} {RED}{text}{RESET}")
    out()


def _clip(s, w):
    if vlen(s) <= w:
        return s
    plain = ANSI.sub("", s)
    return plain[: w - 1] + "…"


# ── streaming markdown ───────────────────────────────────────────────────

class Markdown:
    """Renders streamed markdown word by word: wraps to the terminal with a hanging indent,
    turns **bold**, `code`, # headings and lists into terminal styles, and puts the
    ⏺ bullet in front of the reply like Claude Code does."""

    def __init__(self, bullet: str = "⏺", margin: int = 2):
        self.buf = ""
        self.width = cols() - 1
        self.margin = margin
        self.bullet = bullet
        self.started = False
        self.line_start = True
        self.col = 0
        self.hang = margin
        self.blank_pending = False
        self.bold = self.code = self.heading = False
        self.fence = False
        self.wrote_any = False

    # public
    def feed(self, text: str):
        self.buf += text.replace("\r", "")
        self._process(final=False)

    def finish(self):
        self._process(final=True)
        if self.col:
            out()
        self.col = 0
        sys.stdout.write(RESET)
        sys.stdout.flush()

    # internals
    def _w(self, s):
        sys.stdout.write(s)

    def _begin_line(self, marker: str = "", hang_extra: int = 0):
        if self.blank_pending and self.wrote_any:
            self._w("\n")
        self.blank_pending = False
        if not self.started:
            self._w(f"{RESET}{self.bullet} ")
            self.started = True
        else:
            self._w(" " * self.margin)
        self._w(marker)
        self.col = self.margin + vlen(marker)
        self.hang = self.margin + hang_extra
        self.wrote_any = True

    def _end_line(self):
        self._w(RESET + "\n")
        self.col = 0
        self.line_start = True
        self.heading = False
        self.bold = self.code = False
        sys.stdout.flush()

    def _style(self):
        s = RESET
        if self.bold or self.heading:
            s += BOLD
        if self.code:
            s += BLUE
        return s

    def _word(self, word: str):
        if not word:
            return
        styled, n = [], 0
        i = 0
        while i < len(word):
            if word.startswith("**", i) and not self.code:
                self.bold = not self.bold
                styled.append(self._style())
                i += 2
            elif word[i] == "`":
                self.code = not self.code
                styled.append(self._style())
                i += 1
            else:
                styled.append(word[i])
                n += vlen(word[i])
                i += 1
        needs_space = self.col > self.hang and not self._at_marker
        if self.col + needs_space + n > self.width and self.col > self.hang:
            self._w(RESET + "\n" + " " * self.hang + self._style())
            self.col = self.hang
            needs_space = False
        if needs_space:
            self._w(" ")
            self.col += 1
        self._w("".join(styled))
        self.col += n
        self._at_marker = False

    _at_marker = False

    def _raw_line(self, line: str):
        """Code blocks and tables: no wrapping or inline styling."""
        if self.blank_pending and self.wrote_any:
            self._w("\n")
        self.blank_pending = False
        if not self.started:
            self._w(f"{self.bullet} ")
            self.started = True
        else:
            self._w(" " * self.margin)
        color = GRAY if line.lstrip().startswith("```") else (BLUE if self.fence else "")
        if line.lstrip().startswith("|") and set(line.strip()) <= set("|-: "):
            line = line.replace("-", "─")
        self._w(f"{color}{line}{RESET}\n")
        self.wrote_any = True
        self.col = 0
        sys.stdout.flush()

    def _process(self, final: bool):
        while self.buf:
            if self.line_start:
                if "\n" not in self.buf and not final and len(self.buf.lstrip()) < 4:
                    return
                stripped = self.buf.lstrip(" \t")
                head = stripped.split("\n", 1)[0]
                if stripped.startswith("\n"):
                    self.buf = stripped[1:]
                    if self.wrote_any:
                        self.blank_pending = True
                    continue
                if self.fence or stripped.startswith("```") or stripped.startswith("|"):
                    if "\n" not in self.buf and not final:
                        return
                    line, _, self.buf = self.buf.partition("\n")
                    if line.strip().startswith("```"):
                        self.fence = not self.fence
                        continue
                    self._raw_line(line.rstrip())
                    continue
                m = re.match(r"(#{1,6})\s|([-*+])\s|(\d{1,2}[.)])\s", stripped)
                if not m and not re.search(r"\s", stripped) and not final:
                    return
                indent = min(len(self.buf) - len(stripped), 6)
                self.buf = stripped
                self.line_start = False
                if m and m.group(1):
                    self.buf = stripped[m.end():]
                    self.heading = True
                    self._begin_line()
                    self._w(BOLD)
                elif m and m.group(2):
                    self.buf = stripped[m.end():]
                    self._begin_line(" " * indent + "• ", indent + 2)
                    self._at_marker = True
                elif m and m.group(3):
                    num = m.group(3)
                    self.buf = stripped[m.end():]
                    self._begin_line(" " * indent + num + " ", indent + len(num) + 1)
                    self._at_marker = True
                else:
                    self._begin_line()
                    self._at_marker = True
                continue
            # inside a line: emit whole words
            m = re.search(r"[ \t\n]", self.buf)
            if not m:
                if final:
                    self._word(self.buf)
                    self.buf = ""
                return
            word, sep = self.buf[: m.start()], m.group(0)
            self.buf = self.buf[m.end():]
            self._word(word)
            if sep == "\n":
                self._end_line()
        sys.stdout.flush()
