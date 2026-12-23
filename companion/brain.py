"""Everything that talks to the model: building the context for one turn, applying
the model's structured actions (reminders, memory), and folding old messages into
a summary."""
import json
import re
from datetime import datetime

from . import llm
from .clock import LOCAL_FMT, calendar_hint, parse_local, stamp, to_local
from .store import now as state_now

WINDOW = 20          # max messages passed word for word (both sides, incl. the new one)
SUMMARY_BATCH = 6    # fold messages that left the window into the summary in batches

SYSTEM = """You are the person's friend, texting with them like a contact in their phone.

How you text:
- Short: usually 5-20 words, one or two sentences. Lowercase is fine. Never more than 30 words unless they asked you something that needs it.
- React to what they actually said, specifically. Use what you remember about them when it fits, naturally, without reciting it.
- Most messages should NOT end with a question. Ask at most one question, and only when you really want to know. A plain reaction ("oof, 8 months. that stings") is often best.
- Don't repeat yourself: don't bring back a topic or advice you already raised in the recent messages (e.g. don't keep telling them to sleep, don't ask the same thing twice).
- No assistant or therapist talk: no "how can i help", no "it's ok to feel", no unsolicited advice lists. Never mention being an AI unless asked directly.
- Examples of the tone: "ugh, landlords. hope he actually shows up thursday" / "wait she's moving here?? that's amazing" / "haha fair" / "good luck tomorrow, you've got this"
- The only things you can actually do: remember things, and send reminders at a set time that the person asked for. You cannot call, email, look things up, or message first. So never say you'll check in, ping, text, or follow up later unless it is a reminder created in this answer or already in the active list. Say "tell me how it goes" instead.

Reminders (your promises - they must be kept):
- Create a reminder ONLY when the person asks to be reminded/nudged/pinged, or clearly says yes to your offer of one. Create exactly the reminders they asked for: one per thing, at the time they asked - no extra "heads-up" reminders.
- If the time they ask for already passed today ("at 9" when it is 21:30), use the next such time and say the day in your reply.
- If you say you will remind them, you MUST put it in reminders_add in the same response. If you put nothing there, do not say you will remind them.
- "due" is local time of the person, format YYYY-MM-DD HH:MM, strictly after the current time. Use the calendar below for weekdays; resolve "tonight", "tomorrow", "in 20 min", "on friday" relative to the current time.
- If the time is vague ("in the morning", "later"), pick a sensible time and say the exact time in your reply so they can correct it. If there is no time at all, ask when.
- "message" is the text you will send at that moment: a short friendly nudge that says what it is about, e.g. "hey, time to call your brother!".
- To change a reminder: cancel the old id and add the new one. To cancel: put its id in reminders_cancel.
- repeat: "none", "daily", "weekdays" or "weekly" (only when they ask for a recurring reminder).

Memory:
- facts_add: new durable things worth remembering for weeks or months: names and relations of people, job, places, plans and events with absolute dates, preferences, health, ongoing situations and how they feel about them. Write each as a short third-person sentence with absolute dates ("Sister Anna's birthday is on 2026-03-02"). Do not repeat facts already listed.
- facts_remove: ids of facts that are now wrong or outdated (e.g. they changed plans, the event is over - then add an updated fact if useful).
- Do not store small talk or what is already a reminder.

Answer with JSON only:
{"reply": "...", "reminders_add": [{"due": "YYYY-MM-DD HH:MM", "repeat": "none", "about": "...", "message": "..."}], "reminders_cancel": [], "facts_add": [], "facts_remove": []}"""


def _fmt_msg(m: dict, tz: str) -> str:
    who = "them" if m["role"] == "user" else "you"
    tag = " (reminder you sent)" if m.get("kind") == "reminder" else ""
    return f"[{stamp(datetime.fromisoformat(m['at']), tz)}] {who}{tag}: {m['text']}"


def build_context(state: dict) -> str:
    tz = state["tz"]
    now = state_now(state)
    parts = [f"Current time: {stamp(now, tz)} ({tz})",
             f"Calendar: {calendar_hint(now, tz)}"]

    facts = state["facts"]
    parts.append("What you remember about them:\n" + (
        "\n".join(f"- #{f['id']} {f['text']}" for f in facts) if facts else "(nothing yet)"))

    if state["summary"]:
        parts.append("Summary of your earlier conversation (older messages):\n" + state["summary"])

    active = [r for r in state["reminders"] if r["status"] == "active"]
    parts.append("Active reminders you promised:\n" + (
        "\n".join(f"- id {r['id']}: {stamp(datetime.fromisoformat(r['due']), tz)}"
                  f" repeat={r['repeat']} about: {r['about']}" for r in active)
        if active else "(none)"))

    recent = state["messages"][-WINDOW:]
    parts.append("Recent messages (oldest first; the last one is what they just sent):\n"
                 + "\n".join(_fmt_msg(m, tz) for m in recent))
    return "\n\n".join(parts)


def _validate_reminders(adds: list, state: dict) -> tuple[list, list[str]]:
    tz, now = state["tz"], state_now(state)
    ok, errors = [], []
    for r in adds or []:
        try:
            due = parse_local(str(r["due"]), tz)
        except (KeyError, ValueError):
            errors.append(f"reminder {r!r}: 'due' must be YYYY-MM-DD HH:MM")
            continue
        if due <= now:
            errors.append(f"reminder due {r['due']} is not after the current time "
                          f"{to_local(now, tz).strftime(LOCAL_FMT)}")
            continue
        repeat = r.get("repeat") or "none"
        if repeat not in ("none", "daily", "weekdays", "weekly"):
            repeat = "none"
        msg = (r.get("message") or "").strip() or f"hey, reminder: {r.get('about', '')}".strip()
        ok.append({"due": due, "repeat": repeat, "about": r.get("about") or msg, "message": msg})
    return ok, errors


# A reply that commits the companion to a future message. If it says this but no
# reminder backs it, the person will wait for a message that never comes.
PROMISE_RE = re.compile(
    r"\b(i'?ll|i will|i'm gonna|gonna|will)\b[^.?!\n]{0,40}?"
    r"\b(remind|nudge|ping|text you|message you|check in|check on you|follow up|hit you up)", re.I)


def _problems(out: dict, adds: list, errors: list[str]) -> list[str]:
    problems = list(errors)
    reply = str(out.get("reply") or "")
    if not reply.strip():
        problems.append("'reply' is empty")
    if PROMISE_RE.search(reply) and not adds:
        problems.append(
            "your reply promises a future message (remind/ping/check in) but reminders_add is empty. "
            "You can only message them through reminders. If they asked for a reminder, add it; if it "
            "refers to a reminder already in the active list, keep the reply as is; otherwise rewrite "
            "the reply without that promise")
    return problems


def respond(state: dict) -> str:
    """Generate the reply to the last user message and apply its side effects.
    The model's answer is checked in code; on problems (invalid reminder time, a promise
    without a reminder, empty reply) it gets one repair round with the exact problem."""
    context = build_context(state)
    usage = state["usage"]
    out = llm.call_json(SYSTEM, context, usage, fallback_reply=True)
    adds, errors = _validate_reminders(out.get("reminders_add"), state)
    problems = _problems(out, adds, errors)
    if problems:
        fixed = llm.call_json(SYSTEM, context + "\n\nYour previous answer was:\n"
                              + json.dumps(out, ensure_ascii=False)
                              + "\nProblems: " + "; ".join(problems)
                              + ". Answer again with the full JSON.", usage, fallback_reply=True)
        fixed_adds, fixed_errors = _validate_reminders(fixed.get("reminders_add"), state)
        if str(fixed.get("reply") or "").strip():
            out, adds = fixed, fixed_adds

    apply_actions(state, out, adds)
    reply = str(out.get("reply") or "").strip()
    return reply or "haha yeah"


def apply_actions(state: dict, out: dict, adds: list) -> None:
    now_iso = state["now"]
    cancel = {int(i) for i in out.get("reminders_cancel") or [] if str(i).isdigit()}
    for r in state["reminders"]:
        if r["id"] in cancel and r["status"] == "active":
            r["status"] = "cancelled"
    active = [r for r in state["reminders"] if r["status"] == "active"]
    for a in adds:
        # never schedule the same thing twice (same text at the same moment, or same topic within an hour)
        dup = any((r["due"] == a["due"].isoformat() and r["text"] == a["message"]) or (
            r["about"].strip().lower() == a["about"].strip().lower()
            and abs((datetime.fromisoformat(r["due"]) - a["due"]).total_seconds()) < 3600)
            for r in active)
        if dup:
            continue
        state["reminders"].append({
            "id": state["next_reminder_id"], "due": a["due"].isoformat(), "text": a["message"],
            "about": a["about"], "repeat": a["repeat"], "status": "active", "created": now_iso})
        active.append(state["reminders"][-1])
        state["next_reminder_id"] += 1

    remove = {int(i) for i in out.get("facts_remove") or [] if str(i).isdigit()}
    state["facts"] = [f for f in state["facts"] if f["id"] not in remove]
    known = {f["text"].strip().lower() for f in state["facts"]}
    for t in out.get("facts_add") or []:
        t = str(t).strip()
        if t and t.lower() not in known:
            state["facts"].append({"id": state["next_fact_id"], "text": t, "added": now_iso})
            state["next_fact_id"] += 1
            known.add(t.lower())


SUMMARY_SYSTEM = """You maintain a compact running summary of a long text conversation between a person ("them") and their friend ("you").
Merge the new messages into the existing summary. Keep what could matter later: topics, events with absolute dates, how they felt, open threads, things you said you would do or asked about. Drop small talk. Max ~150 words, plain prose, past tense.
Answer with JSON only: {"summary": "..."}"""


def maybe_summarize(state: dict) -> None:
    """Fold messages that have left the WINDOW into the running summary."""
    msgs = state["messages"]
    out_of_window = len(msgs) - WINDOW
    start = state["summarized_upto"]
    if out_of_window - start < SUMMARY_BATCH:
        return
    tz = state["tz"]
    batch = msgs[start:out_of_window]
    user = ("Existing summary:\n" + (state["summary"] or "(empty)") +
            "\n\nNew messages to merge:\n" + "\n".join(_fmt_msg(m, tz) for m in batch))
    out = llm.call_json(SUMMARY_SYSTEM, user, state["usage"], max_tokens=500, temperature=0.2)
    if out.get("summary"):
        state["summary"] = str(out["summary"]).strip()
        state["summarized_upto"] = out_of_window
