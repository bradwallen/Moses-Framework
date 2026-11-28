#!/usr/bin/env bash
# inject-now.sh — stamp the REAL current time into context on every prompt.
#
# UserPromptSubmit hook. The operator keeps the Moses and the product sessions open for days at a stretch,
# locking the machine and coming back later, so the date a session STARTED goes stale while the
# conversation continues. On 2026-08-10 that produced work from Saturday being described as "today"
# and "this morning" — the events were the most recent thing in the conversation, and conversational
# recency got mistaken for time.
#
# A memory saying "check the clock" is a policy; policy is the weakest layer. This is a mechanism:
# the clock arrives whether or not anyone remembers to look.
#
# Deliberately not fatal — if this ever fails, the prompt still goes through.

set -uo pipefail

EVENT=$(python3 -c 'import json,sys
try: print(json.load(sys.stdin).get("hook_event_name","") or "UserPromptSubmit")
except Exception: print("UserPromptSubmit")' 2>/dev/null)
# A sub-agent gets the clock too (SubagentStart): it starts with none of the session's context.
now=$(date '+%A, %B %-d, %Y at %-I:%M %p %Z')

python3 -c '
import json, sys
now, event = sys.argv[1], sys.argv[2]
print(json.dumps({
    "hookSpecificOutput": {
        "hookEventName": event,
        "additionalContext": (
            "Current date and time: " + now + ". "
            "This session may have been open for days with long gaps between turns, so earlier "
            "events in this conversation are NOT necessarily recent. Before writing today, "
            "yesterday, this morning, or any tense that implies recency, check the actual date of "
            "the thing being described (file mtimes, git log, job records) against the time above."
        ),
    },
    "suppressOutput": True,
}))' "$now" "${EVENT:-UserPromptSubmit}" 2>/dev/null || true
