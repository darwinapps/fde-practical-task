"""Terminal chat loop with a simulated clock.

Commands:
  /new <Area/City> YYYY-MM-DD HH:MM   start a new person in this timezone at this time
  /skip 3h | 45m | 2d | 1h30m         move the clock forward
  /goto YYYY-MM-DD HH:MM              move the clock forward to this local moment
  /quit                               exit (state is always saved)
Anything else is a message to the companion.
"""
import argparse
import os
import shutil
import sys
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import brain, store
from .clock import parse_duration, parse_local, stamp

DEFAULT_STATE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "data", "state.json")


class Chat:
    def __init__(self, state_path: str, out=sys.stdout):
        self.path = state_path
        self.state = store.load(state_path)
        self.out = out

    # ---- output -------------------------------------------------------
    def say(self, line: str) -> None:
        print(line, file=self.out, flush=True)

    def info(self, line: str) -> None:
        print(f"  ({line})", file=self.out, flush=True)

    def prompt(self) -> str:
        if self.state is None:
            return "> "
        return f"[{stamp(store.now(self.state), self.state['tz'])}] you: "

    def save(self) -> None:
        store.save(self.path, self.state)

    # ---- commands -----------------------------------------------------
    def handle(self, line: str) -> bool:
        """Process one input line. Returns False to quit."""
        line = line.strip()
        if not line:
            return True
        if line.startswith("/"):
            cmd, _, arg = line.partition(" ")
            cmd, arg = cmd.lower(), arg.strip()
            try:
                if cmd == "/new":
                    self.cmd_new(arg)
                elif cmd == "/skip":
                    self.advance_to(self._now() + parse_duration(arg))
                elif cmd == "/goto":
                    self.cmd_goto(arg)
                elif cmd in ("/quit", "/exit"):
                    return False
                else:
                    self.info("commands: /new <timezone> YYYY-MM-DD HH:MM, /skip 3h, /goto YYYY-MM-DD HH:MM, /quit")
            except ValueError as e:
                self.info(str(e))
            return True
        self.user_message(line)
        return True

    def _now(self) -> datetime:
        if self.state is None:
            raise ValueError("start with /new <timezone> YYYY-MM-DD HH:MM")
        return store.now(self.state)

    def cmd_new(self, arg: str) -> None:
        parts = arg.split()
        if len(parts) != 3:
            raise ValueError("usage: /new America/New_York 2026-02-09 18:00")
        tz = parts[0]
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"unknown timezone {tz!r}")
        start = parse_local(f"{parts[1]} {parts[2]}", tz)
        if self.state is not None and self.state["messages"]:
            # keep the previous person's conversation instead of destroying it
            archive = self.path.replace(".json", "") + f".{datetime.now():%Y%m%d-%H%M%S}.json"
            shutil.copy(self.path, archive)
        self.state = store.empty_state(tz, start)
        self.save()
        self.info(f"new person in {tz}, clock at {stamp(start, tz)}")
        self.info("the clock is simulated and moves only with /skip or /goto, e.g. /skip 1h")

    def cmd_goto(self, arg: str) -> None:
        now = self._now()
        target = parse_local(arg, self.state["tz"])
        if target < now:
            raise ValueError("the clock only moves forward")
        self.advance_to(target)

    # ---- time and reminders -------------------------------------------
    def advance_to(self, target: datetime) -> None:
        """Move the clock, delivering every reminder that becomes due on the way,
        each stamped with the moment it was due."""
        st, tz = self.state, self.state["tz"]
        while True:
            due = [r for r in st["reminders"]
                   if r["status"] == "active" and datetime.fromisoformat(r["due"]) <= target]
            if not due:
                break
            r = min(due, key=lambda r: (r["due"], r["id"]))
            at = datetime.fromisoformat(r["due"])
            st["now"] = max(at, store.now(st)).isoformat()
            st["messages"].append({"role": "companion", "kind": "reminder", "text": r["text"],
                                   "at": st["now"], "reminder_id": r["id"]})
            nxt = store.next_occurrence(at, r["repeat"], tz)
            if nxt:
                r["due"] = nxt.isoformat()
            else:
                r["status"] = "done"
            self.save()
            self.say(f"[{stamp(at, tz)}] companion: {r['text']}")
        st["now"] = target.isoformat()
        self.save()

    # ---- chat ---------------------------------------------------------
    def user_message(self, text: str) -> None:
        if self.state is None:
            self.info("start with /new <timezone> YYYY-MM-DD HH:MM")
            return
        st = self.state
        st["messages"].append({"role": "user", "kind": "chat", "text": text, "at": st["now"]})
        self.save()
        try:
            brain.maybe_summarize(st)
            reply = brain.respond(st)
        except Exception as e:  # network/model failure: keep the message, tell the user
            st["messages"].pop()
            self.save()
            self.info(f"model call failed, message not sent: {e}")
            return
        st["messages"].append({"role": "companion", "kind": "chat", "text": reply, "at": st["now"]})
        self.save()
        self.say(f"[{stamp(store.now(st), st['tz'])}] companion: {reply}")


def main() -> None:
    ap = argparse.ArgumentParser(description="companion chat")
    ap.add_argument("--state", default=os.environ.get("COMPANION_STATE", DEFAULT_STATE),
                    help="state file (default: data/state.json)")
    args = ap.parse_args()
    chat = Chat(args.state)
    interactive = sys.stdin.isatty()
    if interactive:
        if chat.state is None:
            chat.info("no conversation yet - start with /new America/New_York 2026-02-09 18:00")
        else:
            chat.info(f"continuing conversation ({len(chat.state['messages'])} messages)")
    while True:
        try:
            if interactive:
                line = input(chat.prompt())
            else:
                line = sys.stdin.readline()
                if not line:
                    break
                line = line.rstrip("\n")
                if not line.strip() or line.lstrip().startswith("#"):
                    continue  # blank lines and comments in conversation files
                # echo the input so piped runs produce a full transcript
                print(line if line.startswith("/") else chat.prompt() + line, flush=True)
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not chat.handle(line):
            break


if __name__ == "__main__":
    main()
