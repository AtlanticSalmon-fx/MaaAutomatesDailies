"""Chat assistant: turns plain Chinese requests into MAD runs.

Layers:
  intents.py  local rules for frequent requests (free, offline)
  tools.py    the only actions the assistant can take, validated in code
  guard.py    potions and Originite Prime always need an explicit confirmation
  knowledge.py  finds passages in the bundled documents for usage questions
  session.py  conversation state and the pending confirmation
  cli.py      JSON-lines entry used by the Windows chat window

The assistant never builds raw MAA task JSON: every action becomes a
run_daily.py command line, which the launcher runs like any other job.
"""
