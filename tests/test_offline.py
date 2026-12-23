"""Deterministic tests of everything that is code, not model: clock, reminder delivery,
persistence, the 20-message window and the guards around the model's answer.
The model is replaced by a scripted fake, so this costs nothing.

    uv run python -m unittest tests/test_offline.py -v
"""
import io
import os
import sys
import tempfile
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from companion import brain, llm, store  # noqa: E402
from companion.app import Chat  # noqa: E402
from companion.clock import parse_duration, parse_local, stamp  # noqa: E402


class FakeModel:
    """Replaces llm.call_json; returns scripted answers and records the prompts."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []

    def __call__(self, system, user, usage, **kw):
        if system == brain.SUMMARY_SYSTEM:
            return {"summary": "talked about the dog Mochi"}
        self.prompts.append(user)
        a = self.answers.pop(0) if self.answers else {"reply": "ok"}
        return a(user) if callable(a) else a


class Base(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "state.json")
        self.out = io.StringIO()
        self.chat = Chat(self.path, out=self.out)
        self._orig = llm.call_json

    def tearDown(self):
        llm.call_json = self._orig

    def fake(self, *answers):
        f = FakeModel(answers)
        llm.call_json = f
        return f

    def lines(self):
        return self.out.getvalue().splitlines()


class ClockTests(unittest.TestCase):
    def test_durations(self):
        self.assertEqual(parse_duration("3h"), timedelta(hours=3))
        self.assertEqual(parse_duration("1h30m"), timedelta(minutes=90))
        self.assertEqual(parse_duration("2d"), timedelta(days=2))
        with self.assertRaises(ValueError):
            parse_duration("3x")

    def test_stamp_uses_person_timezone(self):
        t = parse_local("2026-02-09 18:12", "America/New_York")
        self.assertEqual(stamp(t, "America/New_York"), "Mon 2026-02-09 18:12")
        self.assertEqual(t.hour, 23)  # stored in UTC

    def test_daily_repeat_keeps_local_time_across_dst(self):
        tz = "America/New_York"  # DST starts 2026-03-08
        t = parse_local("2026-03-07 07:30", tz)
        nxt = store.next_occurrence(t, "daily", tz)
        self.assertEqual(stamp(nxt, tz), "Sun 2026-03-08 07:30")

    def test_weekdays_skip_weekend(self):
        tz = "Europe/Berlin"
        t = parse_local("2026-03-06 07:30", tz)  # Friday
        self.assertEqual(stamp(store.next_occurrence(t, "weekdays", tz), tz), "Mon 2026-03-09 07:30")


class ReminderTests(Base):
    def test_task_example(self):
        self.chat.handle("/new America/New_York 2026-02-09 18:12")
        self.fake({"reply": "sure, 9 it is", "reminders_add": [
            {"due": "2026-02-09 21:00", "repeat": "none", "about": "call brother",
             "message": "hey, time to call your brother"}]})
        self.chat.handle("remind me at 9 tonight to call my brother")
        self.assertIn("[Mon 2026-02-09 18:12] companion: sure, 9 it is", self.lines())
        self.chat.handle("/skip 4h")
        self.assertIn("[Mon 2026-02-09 21:00] companion: hey, time to call your brother", self.lines())
        self.assertEqual(stamp(store.now(self.chat.state), "America/New_York"), "Mon 2026-02-09 22:12")

    def test_several_due_in_one_skip_arrive_in_order_and_once(self):
        self.chat.handle("/new Europe/London 2026-05-01 08:00")
        self.fake({"reply": "ok", "reminders_add": [
            {"due": "2026-05-01 12:00", "about": "b", "message": "B"},
            {"due": "2026-05-01 09:00", "about": "a", "message": "A"},
            {"due": "2026-05-02 09:00", "about": "d", "message": "D", "repeat": "daily"}]})
        self.chat.handle("remind me of stuff")
        self.chat.handle("/goto 2026-05-03 10:00")
        got = [l for l in self.lines() if l.endswith((": A", ": B", ": D"))]
        self.assertEqual(got, ["[Fri 2026-05-01 09:00] companion: A",
                               "[Fri 2026-05-01 12:00] companion: B",
                               "[Sat 2026-05-02 09:00] companion: D",
                               "[Sun 2026-05-03 09:00] companion: D"])
        self.chat.handle("/skip 1h")
        self.assertEqual(len([l for l in self.lines() if l.endswith(": A")]), 1)

    def test_cancel(self):
        self.chat.handle("/new Europe/London 2026-05-01 08:00")
        self.fake({"reply": "ok", "reminders_add": [{"due": "2026-05-01 09:00", "about": "a", "message": "A"}]},
                  {"reply": "cancelled", "reminders_cancel": [1]})
        self.chat.handle("remind me at 9")
        self.chat.handle("never mind")
        self.chat.handle("/skip 3h")
        self.assertFalse(any(l.endswith(": A") for l in self.lines()))

    def test_goto_backwards_refused(self):
        self.chat.handle("/new Europe/London 2026-05-01 08:00")
        self.chat.handle("/goto 2026-04-01 08:00")
        self.assertIn("only moves forward", self.out.getvalue())

    def test_past_time_gets_repaired(self):
        self.chat.handle("/new Europe/London 2026-05-01 22:00")
        f = self.fake({"reply": "ok 9", "reminders_add": [{"due": "2026-05-01 09:00", "about": "x", "message": "X"}]},
                      {"reply": "ok, 9 tomorrow", "reminders_add": [{"due": "2026-05-02 09:00", "about": "x", "message": "X"}]})
        self.chat.handle("remind me at 9")
        self.assertEqual(len(f.prompts), 2)
        self.assertIn("not after the current time", f.prompts[1])
        self.assertEqual(self.chat.state["reminders"][0]["due"][:10], "2026-05-02")

    def test_duplicate_reminder_dropped(self):
        self.chat.handle("/new Europe/London 2026-05-01 08:00")
        r = {"due": "2026-05-01 09:00", "about": "call mum", "message": "call mum!"}
        self.fake({"reply": "ok", "reminders_add": [r, dict(r)]})
        self.chat.handle("remind me at 9 to call mum")
        self.assertEqual(len(self.chat.state["reminders"]), 1)


class GuardTests(Base):
    def test_promise_without_reminder_is_repaired(self):
        self.chat.handle("/new Europe/London 2026-05-20 23:00")
        f = self.fake({"reply": "sleep well, i'll check in on you tomorrow morning"},
                      {"reply": "sleep well, tell me how it goes"})
        self.chat.handle("ok going to sleep")
        self.assertEqual(len(f.prompts), 2)
        self.assertIn("promises a future message", f.prompts[1])
        self.assertTrue(self.lines()[-1].endswith("tell me how it goes"))

    def test_promise_with_reminder_is_fine(self):
        self.chat.handle("/new Europe/London 2026-05-20 20:00")
        f = self.fake({"reply": "i'll remind you at 9", "reminders_add": [
            {"due": "2026-05-20 21:00", "about": "x", "message": "X"}]})
        self.chat.handle("remind me at 9")
        self.assertEqual(len(f.prompts), 1)

    def test_model_failure_keeps_conversation_consistent(self):
        self.chat.handle("/new Europe/London 2026-05-20 20:00")

        def boom(*a, **k):
            raise RuntimeError("network down")
        llm.call_json = boom
        self.chat.handle("hello?")
        self.assertIn("model call failed", self.out.getvalue())
        self.assertEqual(self.chat.state["messages"], [])

    def test_plain_text_fallback(self):
        class R:  # minimal fake response object
            def __init__(self, text):
                self.choices = [type("C", (), {"message": type("M", (), {"content": text})()})()]
                self.usage = None
        orig = llm._create
        llm._create = lambda **kw: R("haha same")
        try:
            self.assertEqual(llm.call_json("s", "u", {}, fallback_reply=True), {"reply": "haha same"})
            with self.assertRaises(RuntimeError):
                llm.call_json("s", "u", {})
        finally:
            llm._create = orig


class MemoryTests(Base):
    def test_window_is_at_most_20_messages_and_restart_continues(self):
        self.chat.handle("/new Asia/Tokyo 2026-06-01 09:00")
        f = self.fake(*[{"reply": f"r{i}", "facts_add": ["Dog is called Mochi"] if i == 0 else []}
                        for i in range(15)])
        for i in range(15):
            Chat(self.path, out=self.out).handle(f"msg {i}") if i else self.chat.handle(f"msg {i}")
        chat2 = Chat(self.path, out=self.out)  # restart
        self.assertEqual(len(chat2.state["messages"]), 30)
        ctx = brain.build_context(chat2.state)
        self.assertEqual(ctx.count("] them: ") + ctx.count("] you: "), 20)
        self.assertNotIn("msg 0\n", ctx)
        self.assertIn("Dog is called Mochi", ctx)  # old info reaches the model as a fact
        self.assertIn("talked about the dog Mochi", ctx)  # and through the summary
        # every reply prompt had at most 20 verbatim messages
        for p in f.prompts:
            if "Recent messages" in p:
                self.assertLessEqual(p.split("Recent messages")[1].count("\n["), 20)


if __name__ == "__main__":
    unittest.main()
