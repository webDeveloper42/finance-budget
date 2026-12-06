"""Penny: a local AI budget coach for Finance Budget. Run `penny`, or `penny -p "question"`."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading

from .. import money
from ..model import Budget, default_path
from ..money import fmt, this_month
from . import llm, systems, ui
from .tools import GoalStore, Tools, snapshot, typical_month, with_hints

PERSONA = os.path.join(os.path.dirname(__file__), "persona.md")
MAX_TOOL_ROUNDS = 5
HISTORY_BUDGET = 16000      # characters of chat kept besides the system prompt (~4.5k tokens)
NOTES_MAX = 4000            # characters read from a notes file (~1.1k tokens; it rides in the prompt)

COMMANDS = {
    "/help": "show commands and shortcuts",
    "/status": "Ready to Assign, balances, overspending",
    "/goals": "list saved goals · /goals add <text> · /goals rm <n> · /goals file <notes>",
    "/system": "show or pick your budgeting system · /system <name> · /system custom <rules> · /system file <notes>",
    "/context": "show exactly what Penny knows about your budget",
    "/refresh": "reload the budget (automatic when the file changes)",
    "/clear": "start a fresh conversation",
    "/model": "show or switch the Ollama model · /model <name>",
    "/exit": "quit (or ctrl+d)",
}


def persona() -> str:
    with open(PERSONA) as f:
        return f.read().strip()


def read_notes(path: str) -> tuple[str, str]:
    """(text, note) from a notes file the person points at. Raises ValueError with a readable reason;
    `note` says when the file was cut short to fit the model's context."""
    full = os.path.abspath(os.path.expanduser(path.strip().strip("'\"")))
    try:
        with open(full, encoding="utf-8") as f:
            text = f.read(NOTES_MAX + 1)
    except FileNotFoundError:
        raise ValueError(f"No file at {full}")
    except IsADirectoryError:
        raise ValueError(f"{full} is a folder, not a file")
    except UnicodeDecodeError:
        raise ValueError(f"{os.path.basename(full)} isn't a text file")
    except OSError as e:
        raise ValueError(f"Can't read {full}: {e.strerror}")
    text = text.strip()
    if not text:
        raise ValueError(f"{os.path.basename(full)} is empty")
    note = ""
    if len(text) > NOTES_MAX:
        text = text[:NOTES_MAX]
        note = f"only the first {NOTES_MAX:,} characters were read"
    return text, note


def expand_mentions(text: str) -> tuple[str, list[str]]:
    """Attach the contents of any @file the person mentions (@notes.md, @~/budget/plan.txt).
    Returns the message for the model and the files attached; words like @home that aren't files stay as typed."""
    attached, parts = [], []
    for m in re.finditer(r"(?<!\S)@(\S+)", text):
        path = m.group(1).rstrip(".,;:!?)")
        if not os.path.isfile(os.path.expanduser(path)):
            continue
        try:
            notes, note = read_notes(path)
        except ValueError:
            continue
        attached.append(path)
        parts.append(f"\n\n--- contents of {path}" + (f" ({note})" if note else "") + f" ---\n{notes}\n--- end of {path} ---")
    return text + "".join(parts), attached


class Session:
    def __init__(self, budget_path: str, model: str):
        self.path = budget_path
        self.model = model
        data_dir = os.path.dirname(os.path.abspath(budget_path))
        stem = os.path.splitext(os.path.basename(budget_path))[0]
        self.goals = GoalStore(os.path.join(data_dir, f"penny-{stem}.db"),
                               legacy_json=os.path.join(data_dir, f"penny-goals-{stem}.json"))
        self.last_chat = self.goals.recent_chat(2)    # end of the previous session, read once
        self.b = None
        self.mtime = None
        self.messages: list[dict] = []
        self.load_budget()

    # ── budget / context ──
    def load_budget(self):
        if self.b:
            self.b.close()
        self.b = Budget(self.path)
        self.b.process_scheduled()
        money.CURRENCY = self.b.get("currency", "$")
        self.tools = Tools(self.b, self.goals)
        self.mtime = self._file_mtime()
        self.set_system()

    def _file_mtime(self):
        try:
            return os.path.getmtime(self.path)
        except OSError:
            return None

    def maybe_reload(self) -> bool:
        if self._file_mtime() != self.mtime:
            self.load_budget()
            return True
        return False

    def system_prompt(self) -> str:
        self.snap = snapshot(self.b, self.goals)
        prompt = persona() + "\n\n" + self.system_section() + "\n\nBUDGET SNAPSHOT\n" + self.snap
        since = self.goals.system.get("since_chat", 0)
        last_chat = [m for m in self.last_chat if m["id"] > since]
        if last_chat:
            prompt += "\n\nEND OF YOUR LAST CHAT WITH THEM (for continuity; numbers may be out of date):\n" + "\n".join(
                f"{'Them' if m['role'] == 'user' else 'You'}: {m['content'][:300]}" for m in last_chat)
        return prompt

    def system_section(self) -> str:
        tm = typical_month(self.b, this_month())
        return systems.prompt(self.goals.system, self.b, tm[0] if tm else None)

    def set_system(self):
        msg = {"role": "system", "content": self.system_prompt()}
        if self.messages and self.messages[0]["role"] == "system":
            self.messages[0] = msg
        else:
            self.messages.insert(0, msg)

    def trim(self):
        """Drop the oldest exchanges once the chat outgrows the model's context window."""
        def size():
            return sum(len(m.get("content") or "") + len(json.dumps(m.get("tool_calls", ""))) for m in self.messages[1:])
        while size() > HISTORY_BUDGET and len(self.messages) > 2:
            del self.messages[1]
            while len(self.messages) > 1 and self.messages[1]["role"] != "user":
                del self.messages[1]

    def warm_up(self):
        """Have Ollama load the model and read the system prompt while the person is typing,
        so the first reply reuses the cached prompt instead of reading it from scratch."""
        def run():
            try:
                llm.chat(self.model, self.messages[:1], tools=self.tools.schemas(), num_predict=1)
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    # ── one user turn ──
    def ask(self, text: str, interactive: bool = True) -> str:
        """Run the model with tools until it answers. Streams to the terminal when interactive."""
        if self.maybe_reload() and interactive:
            ui.notice("Budget changed on disk, reloaded")
        text_for_model, attached = expand_mentions(text)
        if attached and interactive:
            ui.notice("Read " + ", ".join(attached))
        content, direct = with_hints(text_for_model, self.snap)
        content += systems.reminder(self.goals.system)
        self.messages.append({"role": "user", "content": content})
        self.trim()
        turn_start = len(self.messages) - 1
        stop = threading.Event()
        spinner = ui.Spinner()
        final = ""
        errors = 0
        for round_ in range(MAX_TOOL_ROUNDS + 1):
            md = ui.Markdown() if interactive else None
            state = {"held": "", "mode": None}       # mode: None until we know if it's text or leaked JSON

            def on_text(chunk):
                if not interactive:
                    return
                if state["mode"] is None:
                    state["held"] += chunk
                    s = state["held"].lstrip()
                    if not s:
                        return
                    state["mode"] = "json" if s[0] in "{<" else "text"
                    if state["mode"] == "text":
                        spinner.stop()
                        md.feed(state["held"])
                elif state["mode"] == "text":
                    md.feed(chunk)

            spinner.start(spinner.verb if round_ else None)
            try:
                # out of rounds, or stuck repeating a broken call: make it answer with what it has
                tools = self.tools.schemas() if round_ < MAX_TOOL_ROUNDS and errors < 2 else None
                content, calls, _ = llm.chat(self.model, self.messages, tools=tools, on_text=on_text, stop=stop)
            except KeyboardInterrupt:
                stop.set()
                spinner.stop()
                if md:
                    md.finish()
                    ui.notice("Interrupted by user", ui.RED)
                del self.messages[turn_start:]
                return ""
            finally:
                spinner.stop()
            if interactive:
                if state["mode"] == "text":
                    md.finish()
                    print()
                elif content and not calls:      # held text that turned out not to be a tool call
                    md.feed(content)
                    md.finish()
                    print()
            msg = {"role": "assistant", "content": content}
            if calls:
                msg["tool_calls"] = calls
            self.messages.append(msg)
            if not calls:
                if not content.strip() and round_ < MAX_TOOL_ROUNDS and errors < 2:
                    self.messages.pop()     # the model sometimes ends a turn silently; ask once more
                    errors = 2              # …without tools, so it has to answer in words
                    continue
                final = content
                self.goals.log("user", text)
                self.goals.log("assistant", final)
                break
            goals_changed = False
            for c in calls:
                fn = c.get("function", {})
                name, args = fn.get("name", ""), fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                data, summary = self.tools.call(name, args)
                failed = isinstance(data, dict) and "error" in data
                errors += failed
                if interactive:
                    ui.tool_call(self.tools.label(name), args)
                    ui.tool_result(summary, error=failed)
                self.messages.append({"role": "tool", "tool_name": name,
                                      "content": json.dumps(data, default=str)})
                goals_changed |= name in ("remember_goal", "forget_goal", "set_budget_system")
            if goals_changed:
                self.set_system()
        return final


# ── slash commands ───────────────────────────────────────────────────────

def show_help():
    ui.out(f" {ui.BOLD}Commands{ui.RESET}")
    for k, v in COMMANDS.items():
        ui.out(f"  {ui.ACCENT}{k:<10}{ui.RESET} {ui.GRAY}{v}{ui.RESET}")
    ui.out()
    ui.out(f" {ui.BOLD}Shortcuts{ui.RESET}")
    for k, v in [("ctrl+c", "interrupt Penny, or press twice to quit"), ("ctrl+d", "quit"),
                 ("↑ / ↓", "previous messages"), ("tab", "complete a /command"),
                 ("\\ + enter", "continue your message on the next line")]:
        ui.out(f"  {ui.ACCENT}{k:<10}{ui.RESET} {ui.GRAY}{v}{ui.RESET}")
    ui.out()


def show_status(s: Session):
    b = s.b
    mv = b.month_view(this_month())
    color = ui.GREEN if mv.rta > 0 else ui.RED if mv.rta < 0 else ui.GRAY
    ui.out(f"{ui.ACCENT}⏺{ui.RESET} {ui.BOLD}{b.get('name', 'My Budget')}{ui.RESET} · "
           f"{money.month_label(this_month())}")
    ui.out(f"  {ui.GRAY}⎿{ui.RESET}  Ready to Assign  {color}{ui.BOLD}{fmt(mv.rta)}{ui.RESET}")
    aom = b.age_of_money()
    if aom is not None:
        ui.out(f"     Age of Money     {aom} days")
    for a in b.accounts(include_closed=False):
        c = ui.RED if a["balance"] < 0 else ""
        ui.out(f"     {a['name']:<20} {c}{fmt(a['balance']):>14}{ui.RESET}")
    over = [c for c in mv.by_id.values() if c.m.available < 0]
    for c in over:
        ui.out(f"     {ui.RED}overspent {c.name:<14} {fmt(c.m.available):>12}{ui.RESET}")
    under = sum(c.goal.underfunded for c in mv.by_id.values() if c.goal)
    if under:
        ui.out(f"     {ui.YELLOW}underfunded targets {fmt(under):>14}{ui.RESET}")
    ui.out()


def show_goals(s: Session, arg: str):
    parts = arg.split(maxsplit=1)
    if parts and parts[0] == "file":
        if len(parts) < 2:
            ui.notice("Point it at your notes: /goals file ~/notes/goals.txt", ui.RED)
            return
        try:
            notes, note = read_notes(parts[1])
        except ValueError as e:
            ui.notice(str(e), ui.RED)
            return
        ui.notice(f"Read {parts[1]}" + (f" ({note})" if note else ""))
        s.ask("These are my notes about my money goals. Save each separate goal in them with remember_goal "
              "(with the dollar amount and YYYY-MM date when the notes give one), skipping any I already "
              "have saved, then tell me briefly what you saved.\n\n--- my notes ---\n" + notes + "\n--- end ---")
        return
    if parts and parts[0] == "add" and len(parts) > 1:
        g = s.goals.add(parts[1])
        s.set_system()
        s.warm_up()
        ui.notice(f"Saved goal #{g['id']}", ui.GREEN)
        return
    if parts and parts[0] in ("rm", "remove", "del") and len(parts) > 1:
        try:
            g = s.goals.remove(int(parts[1].lstrip("#")))
        except ValueError:
            g = None
        s.set_system()
        s.warm_up()
        ui.notice(f"Removed goal #{g['id']}" if g else f"No goal {parts[1]}", ui.GREEN if g else ui.RED)
        return
    lines = s.goals.lines()
    ui.out(f"{ui.ACCENT}⏺{ui.RESET} {ui.BOLD}Your goals{ui.RESET}")
    if not lines:
        ui.notice("None yet. Tell Penny what you're saving for, or /goals add <text>")
        return
    for i, ln in enumerate(lines):
        ui.out(f"  {ui.GRAY}{'⎿' if i == 0 else ' '}{ui.RESET}  {ln}")
    ui.out()


def show_system(s: Session, arg: str):
    if arg:
        word, _, rest = arg.partition(" ")
        if word.lower() == "file":
            if not rest.strip():
                ui.notice("Point it at your notes: /system file ~/notes/my-budget-rules.md", ui.RED)
                return
            try:
                rules, note = read_notes(rest)
            except ValueError as e:
                ui.notice(str(e), ui.RED)
                return
            label = os.path.splitext(os.path.basename(rest.strip().strip("'\"")))[0].replace("_", " ").replace("-", " ")
            s.goals.set_system("custom", rules, label)
            if note:
                ui.notice(f"Note: {note}", ui.YELLOW)
        elif word.lower() == "custom":
            if not rest.strip():
                ui.notice("Describe it: /system custom <your rules>, e.g. "
                          "/system custom 60% bills, 25% savings, 15% fun; no credit cards", ui.RED)
                return
            s.goals.set_system("custom", rest)
        else:
            key = systems.find(arg)
            if key is None:
                ui.notice(f"No system called '{arg}'. Pick one from /system, or /system custom <rules>", ui.RED)
                return
            s.goals.set_system(key)
        s.set_system()
        s.warm_up()
        ui.notice(f"Penny now coaches with {systems.name(s.goals.system)}", ui.GREEN)
        return
    cur = s.goals.system
    ui.out(f"{ui.ACCENT}⏺{ui.RESET} {ui.BOLD}Budgeting system{ui.RESET} · {systems.name(cur)}")
    for i, ln in enumerate(s.system_section().splitlines()[1:]):
        ui.out(f"  {ui.GRAY}{'⎿' if i == 0 else ' '}{ui.RESET}  {ln}")
    ui.out()
    ui.out(f" {ui.BOLD}Switch with /system <name>{ui.RESET}")
    for k, n in systems.menu():
        mark = f"{ui.GREEN}●{ui.RESET}" if k == cur["key"] else " "
        ui.out(f"  {mark} {ui.ACCENT}{k:<11}{ui.RESET} {ui.GRAY}{n}{ui.RESET}")
    ui.out(f"  {'●' if cur['key'] == 'custom' else ' '} {ui.ACCENT}{'custom':<11}{ui.RESET} "
           f"{ui.GRAY}/system custom <your rules>{ui.RESET}")
    ui.out()


def handle_command(s: Session, line: str) -> bool:
    """Returns False to quit."""
    cmd, _, arg = line.strip().partition(" ")
    cmd = cmd.lower()
    if cmd in ("/exit", "/quit", "/q"):
        return False
    if cmd in ("/help", "/?", "?"):
        show_help()
    elif cmd == "/status":
        s.maybe_reload()
        show_status(s)
    elif cmd == "/goals":
        show_goals(s, arg.strip())
    elif cmd == "/system":
        show_system(s, arg.strip())
    elif cmd == "/context":
        s.maybe_reload()
        ui.out(f"{ui.ACCENT}⏺{ui.RESET} {ui.BOLD}What Penny sees{ui.RESET} {ui.GRAY}(plus the coaching "
               f"instructions in finance_budget/advisor/persona.md){ui.RESET}")
        for ln in (s.system_section() + "\n\n" + snapshot(s.b, s.goals)).splitlines():
            ui.out(f"  {ui.GRAY}{ln}{ui.RESET}")
        ui.out()
    elif cmd == "/refresh":
        s.load_budget()
        s.warm_up()
        ui.notice("Reloaded your budget", ui.GREEN)
    elif cmd == "/clear":
        s.messages = s.messages[:1]
        ui.notice("Started a new conversation", ui.GREEN)
    elif cmd == "/model":
        if arg.strip():
            try:
                s.model = llm.pick_model(arg.strip())
                s.warm_up()
                ui.notice(f"Now using {s.model}", ui.GREEN)
            except llm.OllamaError as e:
                ui.notice(str(e), ui.RED)
        else:
            try:
                have = ", ".join(llm.models())
            except llm.OllamaError:
                have = "?"
            ui.notice(f"Using {s.model} · installed: {have}")
    else:
        ui.notice(f"Unknown command {cmd}. Try /help", ui.RED)
    return True


# ── main ─────────────────────────────────────────────────────────────────

def _readline(data_dir):
    try:
        import readline
    except ImportError:
        return
    hist = os.path.join(data_dir, "penny-history")
    try:
        readline.read_history_file(hist)
    except OSError:
        pass
    readline.set_history_length(500)
    import atexit
    atexit.register(lambda: _save_history(readline, hist))
    words = list(COMMANDS) + ["/goals add", "/goals rm", "/goals file", "/system custom", "/system file"] + [
        f"/system {k}" for k, _ in systems.menu()]

    def complete(text, state):
        buf = readline.get_line_buffer()
        if not buf.startswith("/"):
            return None
        hits = [w for w in words if w.startswith(buf)]
        return hits[state][len(buf) - len(text):] if state < len(hits) else None
    readline.set_completer_delims(" ")
    readline.set_completer(complete)
    readline.parse_and_bind("tab: complete")


def _save_history(readline, path):
    try:
        readline.write_history_file(path)
    except OSError:
        pass


def read_message(left, right) -> str:
    text = ui.prompt(left, right)
    lines = [text]
    while lines[-1].endswith("\\"):        # backslash-enter continues the message
        lines[-1] = lines[-1][:-1]
        lines.append(input("  "))
    return "\n".join(lines)


def repl(s: Session):
    _readline(os.path.dirname(os.path.abspath(s.path)))
    ui.welcome(s.b.get("name", "My Budget"), s.path, s.model, len(s.goals.items), systems.name(s.goals.system))
    s.warm_up()
    armed = False
    while True:
        right = f"◉ {s.model}"
        left = f"{ui.YELLOW}Press ctrl+c again to exit{ui.GRAY}" if armed else "? for shortcuts"
        try:
            text = read_message(left, right)
        except EOFError:
            break
        except KeyboardInterrupt:
            if armed:
                break
            armed = True
            continue
        armed = False
        if not text.strip():
            continue
        if text.strip().startswith("/") or text.strip() == "?":
            if not handle_command(s, text):
                break
            continue
        try:
            s.ask(text)
        except llm.OllamaError as e:
            ui.error(str(e))
            if s.messages[-1]["role"] == "user":
                s.messages.pop()
    ui.out(f"{ui.GRAY}Bye! Your budget is saved; Penny never changes it.{ui.RESET}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="penny", description="Penny: a private AI budget coach for Finance Budget.")
    ap.add_argument("-f", "--file", dest="budget_file",
                    default=os.environ.get("FINANCE_BUDGET_FILE") or default_path(), help="budget file")
    ap.add_argument("--demo", action="store_true", help="talk about the demo budget instead of yours")
    ap.add_argument("-m", "--model", default=os.environ.get("PENNY_MODEL"),
                    help=f"Ollama model (default: {llm.TUNED}, else {llm.BASE})")
    ap.add_argument("-p", "--print", dest="question", metavar="QUESTION",
                    help="answer one question and exit (good for scripts)")
    ap.add_argument("--setup", action="store_true",
                    help=f"build the tuned '{llm.TUNED}' model in Ollama from {llm.BASE}")
    args = ap.parse_args(argv)

    if args.setup:
        base = args.model or llm.BASE
        print(f"Building {llm.TUNED} from {base}…")
        try:
            llm.create_tuned(persona(), base)
        except llm.OllamaError as e:
            sys.exit(f"error: {e}")
        print(f"Done. Penny will use {llm.TUNED} from now on.")
        return

    path = args.budget_file
    if args.demo:
        path = os.path.join(os.path.dirname(default_path()), "demo.db")
        if not os.path.exists(path):
            from ..demo import seed_demo
            b = Budget(path)
            seed_demo(b)
            b.set("name", "Demo Budget")
            b.close()
    try:
        model = llm.pick_model(args.model)
    except llm.OllamaError as e:
        sys.exit(f"error: {e}")
    s = Session(path, model)
    try:
        if args.question:
            q = args.question if args.question != "-" else sys.stdin.read()
            interactive = ui.TTY
            if interactive:
                ui.echo(q)
            ans = s.ask(q, interactive=interactive)
            if not interactive:
                print(ans.strip())
            return
        repl(s)
    except llm.OllamaError as e:
        sys.exit(f"error: {e}")
    except KeyboardInterrupt:
        sys.exit(130)
    finally:
        s.b.close()


if __name__ == "__main__":
    main()
