# Companion

**The task is in [TASK.md](TASK.md).** Fork this repository to start.

A terminal chat with an AI friend. You need [uv](https://docs.astral.sh/uv/) and a key for an OpenAI-compatible endpoint.

```
export OPENAI_BASE_URL=https://openrouter.ai/api/v1
export OPENAI_API_KEY=...
./chat                       # interactive, the conversation is kept in data/state.json
./chat < conversation.txt    # the same lines from a file
uv run python -m unittest tests/test_offline.py
```

`COMPANION_MODEL` changes the model (default: `anthropic/claude-haiku-5.5`).

The chat has its own clock, which moves only when you move it:

| Command | What it does |
|---|---|
| `/new America/New_York 2026-02-09 18:00` | Starts a new person in this timezone at this time |
| `/skip 3h` | Moves the clock forward (`m`, `h`, `d`) |
| `/goto 2026-02-13 14:00` | Moves the clock forward to this moment |

Reminders that become due appear in the chat when the clock passes their time.

Code: `companion/app.py` (loop, clock, delivery), `brain.py` (prompt, reminders, memory), `store.py` (state), `clock.py`, `llm.py`.
