#!/usr/bin/env python3
"""Whose "yes" was that?

    /home/operator/moses-venv/bin/python confirm_ambiguity_test.py

2026-08-22: another operator opened Peer up to the operator in #the_4_horsemen. Peer offered to take on the product work,
The operator replied "Sounds good!" — to Peer — and Moses filed his own oldest pending proposal, for work
that had already shipped the day before.

The bare-affirmation matcher skips the addressing check on purpose: nobody re-says a bot's name to
agree with it. That reasoning was sound while Moses was the only thing talking to the operator. These pin
the narrower rule that replaces it.
"""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("MOSES_STATE", tempfile.mkdtemp())
import proposals as P                                            # noqa: E402

fails = []
def check(label, cond, detail=""):
    print(f"  {'✓' if cond else '✗'} {label}" + ("" if cond else f"  — {detail}"))
    if not cond: fails.append(label)

MOSES, PEER, OPERATOR = "moses", "peer", "operator"
def msg(ts, who): return {"ts": str(ts), "who": who}
is_self    = lambda m: m["who"] == MOSES
is_machine = lambda m: m["who"] in (MOSES, PEER)
def verdict(history, ts): return P.confirmation_is_for_me(history, ts, is_self=is_self, is_machine=is_machine)

print("the vocabulary is still generous — that part was right")
check("'Sounds good!' still reads as a confirmation", bool(P.CONFIRM.match("Sounds good!")))
check("'affirm' still works (another operator's original complaint)", bool(P.CONFIRM.match("affirm")))

print("\nbut a bare yes is only MINE when nothing else spoke in between")
# history is newest-first, as recent() returns it.
check("THE REAL CASE: Peer spoke after my proposal — refuse to assume",
      not verdict([msg(300, OPERATOR), msg(200, PEER), msg(100, MOSES)], "100"),
      "this is the exchange that filed a completed task")

check("nobody spoke since my proposal — take it",
      verdict([msg(300, OPERATOR), msg(100, MOSES)], "100"))

check("the operator and another operator talking in between does NOT make it ambiguous",
      verdict([msg(400, OPERATOR), msg(300, "guest"), msg(200, OPERATOR), msg(100, MOSES)], "100"),
      "humans conversing is normal; a second AGENT addressing the operator is the ambiguity")

check("my own follow-up message does not count as another agent",
      verdict([msg(400, OPERATOR), msg(250, MOSES), msg(100, MOSES)], "100"))

check("an agent speaking BEFORE my proposal is irrelevant",
      verdict([msg(400, OPERATOR), msg(100, MOSES), msg(50, PEER)], "100"))

print("\nand it degrades rather than crashing on bad input")
check("no proposal timestamp — do not block", verdict([msg(1, PEER)], ""))
check("unparseable timestamp — do not block", verdict([msg(1, PEER)], "not-a-number"))
check("junk in history is skipped", verdict([{"ts": None, "who": PEER}, msg(100, MOSES)], "100"))

print(f"\n{'FAILED: ' + ', '.join(fails) if fails else 'all confirmation-ambiguity checks passed'}")
sys.exit(1 if fails else 0)
