#!/usr/bin/env python3
"""The drift check must not depend on WHO runs it.

    python3 agent/drift_test.py

WHY THIS EXISTS: `check_tracked_units` compared the repo's units against
`Path.home()/.config/systemd/user`. Correct when the operator runs it by hand, wrong every single morning —
the 08:00 standup is a SYSTEM unit running as root, so that resolved to /root and six user units
that were running perfectly well were reported daily as "the repo describes a unit systemd does not
have". It went to the ops channel from 24 August until 26 August.

The cost is not the wrong line, it is the credibility: drift is the only thing watching for real
drift, and a report that cries wolf every morning is one people stop reading. On the morning it was
finally investigated it was also, correctly, reporting undeployed code — buried under six lies.
"""
import importlib.machinery
import importlib.util
import os
import pwd
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_loader(
    "moses_drift", importlib.machinery.SourceFileLoader("moses_drift", str(HERE / "moses-drift")))
drift = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drift)

fails = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}" + ("" if cond else f"  — {detail}"))
    if not cond:
        fails.append(label)


owner_home = Path(pwd.getpwuid(drift.SRC.stat().st_uid).pw_dir)
expected = owner_home / ".config/systemd/user"

print("the user-unit directory belongs to the repo owner, not the caller")
check("it resolves to the owner's home", drift.user_unit_dir() == expected,
      f"{drift.user_unit_dir()} != {expected}")

# The actual failure, reproduced: root ran it and every user unit vanished.
_real_home = os.environ.get("HOME")
try:
    for fake in ("/root", "/nonexistent", "/tmp"):
        os.environ["HOME"] = fake
        check(f"HOME={fake} does not move it", drift.user_unit_dir() == expected,
              f"resolved to {drift.user_unit_dir()}")
finally:
    if _real_home is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = _real_home

# A guard that cannot be wrong is not a guard. If the units ever genuinely stop being where this
# says they are, that is real drift and the check above must not paper over it.
check("and that directory is real", expected.is_dir(), f"{expected} does not exist")

# ── EVERY CHECK MUST BE ADDRESSABLE BY NAME ──────────────────────────────────
# The root cause on 2026-09-02 was not that a check was wrong — `check_deployed_matches_source` was
# exactly right. It was that the only way to run it was the daily sweep, so a true finding could not
# be re-tested when it mattered. A check nobody can re-run on demand has to be believed or ignored.
#
# This asserts the registry stays complete, so the next check added does not quietly inherit the
# same defect. Discovered from the module rather than a hand-kept list — a checker that scans a list
# somebody remembered to update reports clean about the files they remembered.
registered = set(drift.CHECKS.values())
defined = {fn for name, fn in vars(drift).items()
           if name.startswith("check_") and callable(fn)}
missing = sorted(fn.__name__ for fn in defined - registered)
check("every check is addressable with --only", not missing,
      f"not in CHECKS: {', '.join(missing)}")
check("CHECKS names are unique", len(drift.CHECKS) == len(set(drift.CHECKS)))

# ── /opt is only worth comparing while something runs from it ────────────────
# After the listener moves to a user unit running its source directly, /opt/moses is a leftover.
# Comparing it then would report drift every morning about a directory nothing executes — and this
# check is the only thing watching for REAL deploy drift, so a daily false alarm switches off the
# one instrument that matters.
_real_sh = drift.sh
try:
    drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
    drift.sh = lambda argv, env=None: (0, "/home/operator/moses-venv/bin/python /home/operator/Projects/moses/agent/listener.py")
    drift.check_deployed_matches_source()
    check("a /opt nothing runs from is not drift",
          not drift.DRIFT and any("nothing runs from" in a for a in drift.AGREED),
          f"drift={drift.DRIFT} agreed={drift.AGREED[-1:] }")

    drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
    drift.sh = lambda argv, env=None: (0, "/opt/moses/venv/bin/python /opt/moses/listener.py")
    drift.check_deployed_matches_source()
    check("but a /opt that IS running is still compared",
          not any("nothing runs from" in a for a in drift.AGREED),
          "the check skipped a live deployment")

    # BOTH sources have to be unavailable before this is genuinely unanswerable. Since 2026-09-09
    # an unreachable systemctl falls back to the unit FILE, because the standup runs as root and
    # `systemctl --user` cannot answer for the operator — that is what made this check report
    # eleven modules missing from a deleted directory every morning. Being unable to reach systemd
    # is no longer the same as being unable to answer, so this fixture hides the file too.
    drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
    _uud = drift.user_unit_dir
    try:
        drift.sh = lambda argv, env=None: (1, "")
        drift.user_unit_dir = lambda: Path("/nonexistent/systemd/user")
        drift.check_deployed_matches_source()
        check("and when NEITHER systemd nor the unit file can answer, the comparison is not skipped",
              not any("nothing runs from" in a for a in drift.AGREED),
              "could-not-ask was treated as not-running")
    finally:
        drift.user_unit_dir = _uud
finally:
    drift.sh = _real_sh
    drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()


# ── check_work_is_recorded ──────────────────────────────────────────────────────────────────────
# The registry is the estate's memory of what is happening; commits are what actually happened.
# This check exists because the two had silently parted, so the tests below are all about the
# BOUNDARY: newer, older, inside the grace window, and unreadable. A check that says "agreed" when
# it could not look is the failure mode this whole tool was written against.
import datetime as _dt
import json as _json
import subprocess as _sp
import tempfile as _tf

def _repo(tmp, when=None):
    """A real git checkout with one commit, optionally backdated."""
    r = Path(tmp) / "r"
    r.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when.isoformat()
    _sp.run(["git", "init", "-q", str(r)], check=True, env=env)
    (r / "f").write_text("x")
    _sp.run(["git", "-C", str(r), "add", "f"], check=True, env=env)
    _sp.run(["git", "-C", str(r), "commit", "-qm", "a commit"], check=True, env=env)
    return r

def _run(tmp, repo, last_change, status="parked"):
    reg = Path(tmp) / "projects.json"
    proj = {"id": "t", "name": "T", "repo": str(repo), "status": status,
            "stage": "building", "milestones": [], "ideas": []}
    if last_change:
        proj["last_change"] = {"at": last_change.replace(microsecond=0).isoformat(), "by": "test"}
    reg.write_text(_json.dumps({"projects": [proj]}))
    drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
    _was = drift.REGISTRY
    drift.REGISTRY = reg
    try:
        drift.check_work_is_recorded()
        return list(drift.DRIFT), list(drift.BLIND), list(drift.AGREED)
    finally:
        drift.REGISTRY = _was
        drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()

now = _dt.datetime.now()
print()
with _tf.TemporaryDirectory() as tmp:
    r = _repo(tmp, now - _dt.timedelta(days=3))
    d, b, a = _run(tmp, r, now - _dt.timedelta(days=10))
    check("a commit newer than the registry entry is drift",
          any("code moved" in w for w, _ in d), f"got {d}")

    d, b, a = _run(tmp, r, now - _dt.timedelta(hours=1))
    check("a registry entry newer than the commit is not",
          not d and any("no older than" in x for x in a), f"got drift={d} agreed={a}")

    d, b, a = _run(tmp, r, None)
    check("an entry that was never stamped at all is drift",
          any("never been updated" in w for w, _ in d), f"got {d}")

with _tf.TemporaryDirectory() as tmp:
    # INSIDE THE GRACE WINDOW. Work that landed an hour ago is not yet a failure to record it, and
    # firing here is what would get this switched off.
    r = _repo(tmp, now - _dt.timedelta(hours=1))
    d, b, a = _run(tmp, r, now - _dt.timedelta(days=10))
    check("a commit inside the grace window is NOT reported",
          not d, f"fired too early: {d}")

with _tf.TemporaryDirectory() as tmp:
    r = _repo(tmp, now - _dt.timedelta(days=40))
    d, b, a = _run(tmp, r, now - _dt.timedelta(days=40), status="active")
    check("declared active with nothing moving either side is drift",
          any('declared "active"' in w for w, _ in d), f"got {d}")
    d, b, a = _run(tmp, r, now - _dt.timedelta(days=40), status="parked")
    check("the same thing PARKED is not drift",
          not any('declared "active"' in w for w, _ in d), f"parked should be quiet: {d}")

with _tf.TemporaryDirectory() as tmp:
    # An ACTIVE project with no repo must be BLIND, never agreement — work could be happening
    # where this cannot see it. A PARKED one owes no checkout and must stay silent, or nine
    # standing lines bury the one that means something.
    def _norepo(status):
        reg = Path(tmp) / f"projects-{status}.json"
        reg.write_text(_json.dumps({"projects": [{"id": "n", "name": "N", "status": status}]}))
        drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
        _was = drift.REGISTRY; drift.REGISTRY = reg
        try:
            drift.check_work_is_recorded()
            return list(drift.BLIND), list(drift.AGREED)
        finally:
            drift.REGISTRY = _was
            drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()

    b, a = _norepo("active")
    check("an ACTIVE project with no repo is could-not-check, not agreement",
          any("declare no repo" in why for _, why in b) and not a, f"blind={b} agreed={a}")
    b, a = _norepo("parked")
    check("a PARKED project with no repo says nothing at all",
          not b and not a, f"blind={b} agreed={a}")

    # And an unreadable registry must not read as a clean bill of health.
    drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
    _was = drift.REGISTRY; drift.REGISTRY = Path(tmp) / "does-not-exist.json"
    try:
        drift.check_work_is_recorded()
        check("an unreadable registry is could-not-check, not agreement",
              drift.BLIND and not drift.AGREED and not drift.DRIFT,
              f"blind={drift.BLIND} agreed={drift.AGREED}")
    finally:
        drift.REGISTRY = _was
        drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()


# ── The answer must not depend on WHO asks ──────────────────────────────────
#
# THE SAME BUG AS THIS FILE'S HEADER, one layer down. /opt/moses was deleted on 2026-09-02 when the
# listener became a user unit running its source. `deployment_is_live()` was written to notice that
# and stop comparing — but it asked ONLY `systemctl --user`, and the standup runs as ROOT, where
# that talks to root's own manager and cannot answer for the operator. It returned None, callers
# correctly refused to read could-not-ask as not-running, and the 08:00 report named eleven modules
# as missing from a directory deleted on purpose. Every morning for a week, in the report the operator reads.
#
# The unit file says the same thing and any user can read it. What must NOT happen is the opposite
# over-correction: a silent all-clear when nothing could actually be consulted.
_sh, _uud = drift.sh, drift.user_unit_dir
try:
    drift.sh = lambda *a, **k: (1, "")          # systemd unreachable — exactly what root gets
    check("with systemd unreachable, the unit file answers instead of giving up",
          drift.deployment_is_live() is False,
          f"got {drift.deployment_is_live()!r} — the retired /opt/moses reports as drift again")

    drift.user_unit_dir = lambda: Path("/nonexistent/systemd/user")
    check("but with NEITHER source available it says so, rather than assuming",
          drift.deployment_is_live() is None,
          f"got {drift.deployment_is_live()!r} — could-not-ask must never mean not-running")

    drift.user_unit_dir = _uud
    drift.sh = lambda *a, **k: (0, f"/usr/bin/python {drift.DEPLOYED}/listener.py")
    check("and when systemd CAN be asked, its answer decides",
          drift.deployment_is_live() is True,
          f"got {drift.deployment_is_live()!r}")
finally:
    drift.sh, drift.user_unit_dir = _sh, _uud


# ── A milestone that contradicts its own title ───────────────────────────────
#
# The recency check compares TIMESTAMPS — was the registry edited after the last commit — and never
# reads what it says. So the Projects page showed "Delivery chain … (SHIPPED 2026-09-04)" sitting
# unticked, and travel-day mode filed as an idea the day after it shipped, while drift reported
# "declared matches actual". The operator, 2026-09-09: "the Projects page is way off as usual."
#
# The narrowness is the point. A guard that fires on correct work gets switched off, and these
# titles talk about shipping constantly — so only an uppercase SHIPPED/CLOSED with an ISO date
# beside it counts as the entry contradicting itself.
def _reg(tmp, milestones):
    f = Path(tmp) / "projects.json"
    f.write_text(_json.dumps({"projects": [{"id": "p", "milestones": milestones}]}))
    return f

_was_reg = drift.REGISTRY
try:
    with _tf.TemporaryDirectory() as tmp:
        drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
        drift.REGISTRY = _reg(tmp, [{"title": "Delivery chain (SHIPPED 2026-09-04)", "done": False}])
        drift.check_milestone_says_shipped()
        check("an unticked milestone that names a ship date is drift",
              any("contradicts itself" in w for w, _ in drift.DRIFT),
              f"drift={drift.DRIFT}")

        drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
        drift.REGISTRY = _reg(tmp, [{"title": "Delivery chain (SHIPPED 2026-09-04)", "done": True}])
        drift.check_milestone_says_shipped()
        check("and the same milestone ticked is not",
              not drift.DRIFT, f"drift={drift.DRIFT}")

        # The false positive that would get this switched off.
        drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
        drift.REGISTRY = _reg(tmp, [
            {"title": "Nothing is shipped without its help content", "done": False},
            {"title": "Decide what SHIPPED should mean for a flagged feature", "done": False}])
        drift.check_milestone_says_shipped()
        check("prose about shipping, with no date, is left alone",
              not drift.DRIFT, f"drift={drift.DRIFT}")

        drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
        drift.REGISTRY = Path(tmp) / "does-not-exist.json"
        drift.check_milestone_says_shipped()
        check("an unreadable registry is could-not-check, not agreement",
              drift.BLIND and not drift.AGREED, f"blind={drift.BLIND} agreed={drift.AGREED}")
finally:
    drift.REGISTRY = _was_reg
    drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()


# ── Can Moses answer? (2026-10-13: down all night, and the standup said nothing) ──────────────────
print("\nthe standup says when Moses cannot answer, and since when")
import datetime as _dtn  # noqa: E402
with _tf.TemporaryDirectory() as _d:
    _was = (drift.LIVENESS, drift.LIVENESS_LOG, drift._env.PEER_STATE)
    drift.LIVENESS, drift.LIVENESS_LOG = Path(_d) / "liveness.json", Path(_d) / "liveness.jsonl"
    # Since the cutover operator's settings name MOSES_PEER_STATE, and the check reads Moses's REAL heartbeat
    # from there (2026-11-06: these six cases read the live file and failed). The peer folder is the scratch one.
    drift._env.PEER_STATE = Path(_d)
    _now = _dtn.datetime.now().replace(microsecond=0)
    _iso = lambda m: (_now - _dtn.timedelta(minutes=m)).isoformat()   # noqa: E731
    _down = {"verdict": "down", "reason": "login expired — Moses cannot answer anyone until someone re-authenticates"}

    def _run(state, log=()):
        drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
        if state is not None:
            drift.LIVENESS.write_text(_json.dumps(state))
        elif drift.LIVENESS.exists():
            drift.LIVENESS.unlink()
        drift.LIVENESS_LOG.write_text("".join(_json.dumps(r) + "\n" for r in log))
        drift.check_moses_answers()
        return list(drift.DRIFT), list(drift.BLIND), list(drift.AGREED)

    d, b, a = _run({**_down, "at": _iso(10)}, [{"verdict": "healthy", "at": _iso(800)},
                                               {"verdict": "down", "at": _iso(760)}, {"verdict": "down", "at": _iso(10)}])
    check("REGRESSION a Moses who cannot answer is drift, so the standup prints it", len(d) == 1 and "cannot answer" in d[0][0], d)
    check("it says since when: the first failure after the last healthy probe",
          d and _iso(760).replace("T", " ")[:16] in d[0][1], d)
    check("and why", d and "login expired" in d[0][1], d)
    d, b, a = _run({"verdict": "healthy", "at": _iso(5)})
    check("a healthy, recent probe agrees", not d and not b and a, (d, b, a))
    d, b, a = _run({"verdict": "healthy", "at": _iso(200)})
    check("a probe that has not run in over 90 minutes is COULD NOT CHECK, never healthy", not d and b and not a, (d, b, a))
    d, b, a = _run(None)
    check("no probe record at all is COULD NOT CHECK", not d and b and "never run" in b[0][1], (d, b))
    d, b, a = _run({"verdict": "degraded", "reason": "529", "at": _iso(3)}, [{"verdict": "degraded", "at": _iso(3)}])
    check("degraded is drift too: he is not answering", len(d) == 1, d)
    drift.LIVENESS, drift.LIVENESS_LOG, drift._env.PEER_STATE = _was
    drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()


print("\nevery project carries an architecture document (commandment V)")
# 2026-10-22: the listings page ran five days with none, and even a doc in its own repo would not have
# been read here — MOSES_ARCH_DOCS was a hand-kept list no new project ever joined.
with _tf.TemporaryDirectory() as tmp:
    root = Path(tmp) / "Projects"
    root.mkdir()
    def _git(path):
        path.mkdir(parents=True)
        _sp.run(["git", "init", "-q", str(path)], check=True)
        return path
    documented = _git(root / "documented")
    (documented / "docs").mkdir()
    (documented / "docs/ARCHITECTURE.md").write_text("app-documented-thing runs on :8800")
    moses_like = _git(root / "moses-like")
    (moses_like / "agent/docs").mkdir(parents=True)
    (moses_like / "agent/docs/ARCHITECTURE.md").write_text("x")
    _git(root / "undocumented")
    worktree = root / "a-worktree"
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: elsewhere")       # a worktree is the same project, not a new one
    (root / "not-a-repo").mkdir()
    tracked = _git(Path(tmp) / "elsewhere" / "tracked-only")   # tracked in the registry, outside Projects
    reg = Path(tmp) / "projects.json"
    reg.write_text(_json.dumps({"projects": [{"id": "tracked-only", "repo": str(tracked)},
                                             {"id": "no-repo", "repo": ""}]}))
    _was = (drift.PROJECTS_DIR, drift.REGISTRY, drift.ARCH_DOCS)
    drift.PROJECTS_DIR, drift.REGISTRY, drift.ARCH_DOCS = root, reg, []
    try:
        drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
        drift.check_projects_documented()
        named = sorted(w.split(": ", 1)[1] for w, _ in drift.DRIFT)
        check("a project repo with no docs/ARCHITECTURE.md is drift, by name — under Projects or only in the tracker",
              named == ["tracked-only", "undocumented"], f"got {named}")
        check("agent/docs/ARCHITECTURE.md counts, a worktree is not a second project, a plain folder is not one",
              "moses-like" not in named and "a-worktree" not in named and "not-a-repo" not in named, named)
        corpus, read_any = drift.arch_corpus()
        check("a project's own doc is read when looking for undocumented running components",
              read_any and "app-documented-thing" in corpus, corpus[:200])
        (root / "undocumented" / "docs").mkdir()
        (root / "undocumented" / "docs/ARCHITECTURE.md").write_text("y")
        (tracked / "docs").mkdir()
        (tracked / "docs/ARCHITECTURE.md").write_text("z")
        drift.DRIFT.clear(); drift.AGREED.clear()
        drift.check_projects_documented()
        check("once every project has one, it agrees", not drift.DRIFT and drift.AGREED, f"{drift.DRIFT}")
    finally:
        drift.PROJECTS_DIR, drift.REGISTRY, drift.ARCH_DOCS = _was
        drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()

# ── check_one_listener (MF8) ─────────────────────────────────────────────────────────────────────
print("Moses's listener runs in one account")
_was_owners = drift._listener_owners
try:
    for owners, want in ((["operator", "moses"], "drift"), (["moses"], "agreed"), (["moses", "moses"], "agreed"), ([], "blind")):
        drift.DRIFT.clear(); drift.AGREED.clear(); drift.BLIND.clear()
        drift._listener_owners = lambda o=owners: o
        drift.check_one_listener()
        got = "drift" if drift.DRIFT else "agreed" if drift.AGREED else "blind" if drift.BLIND else "nothing"
        check(f"listeners owned by {owners or 'nobody'} → {want}", got == want, got)
    # Watch it fail: the same check with the comparison broken must miss operator + moses (commandment 8).
    _src = (HERE / "moses-drift").read_text()
    _mut = _src.replace("if len(set(owners)) > 1:", "if False:", 1)
    check("the mutant exists (the comparison is still where the test expects)", _mut != _src)
    _ns = {"__name__": "moses_drift_mutant", "__file__": str(HERE / "moses-drift")}
    exec(compile(_mut, "moses-drift-mutant", "exec"), _ns)
    _ns["DRIFT"].clear(); _ns["_listener_owners"] = lambda: ["operator", "moses"]
    _ns["check_one_listener"]()
    check("with the comparison removed, operator + moses is NOT flagged (so the test above can fail)", not _ns["DRIFT"])
finally:
    drift._listener_owners = _was_owners
    drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
print("  live:", drift._listener_owners())

# ── MF8: a unit the agent account runs is checked against ITS copy (2026-11-13) ──────────────────────
# After the move, eleven units read daily as "not installed" or as the operator's switched-off leftover,
# because this check only saw the operator's folder. The agent now reports its own units in units.json.
import hashlib as _h, json as _j, shutil as _sh, tempfile as _tf, time as _t  # noqa: E401,E402

def _units_world(agent_units, op_units, moved=(), report="fresh"):
    w = Path(_tf.mkdtemp(prefix="drift-units-"))
    src, op, peer = w / "agent", w / "op", w / "peer"
    (src / "systemd" / "system").mkdir(parents=True); op.mkdir(); peer.mkdir()
    for n, body in TRACKED.items():
        (src / "systemd" / n).write_text(body)
    for n, body in op_units.items():
        (op / n).write_text(body)
    for n in moved:
        (op / f"{n}.d").mkdir(); (op / f"{n}.d" / "mf8-moved.conf").write_text("[Unit]\n")
    if report != "none":
        doc = {"written": _t.time() - (3 * 3600 if report == "old" else 0), "account": "moses",
               "units": {n: _h.sha256(b.encode()).hexdigest() for n, b in agent_units.items()}}
        (peer / "units.json").write_text(_j.dumps(doc))
    saved = (drift.SRC, drift.user_unit_dir, drift._env.PEER_STATE)
    drift.SRC, drift.user_unit_dir, drift._env.PEER_STATE = src, (lambda: op), peer
    drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
    try:
        drift.check_tracked_units()
    finally:
        drift.SRC, drift.user_unit_dir, drift._env.PEER_STATE = saved
        _sh.rmtree(w, ignore_errors=True)
    # The real /etc/systemd/system is still read; only this world's user units are the point here.
    return [d for _, d in drift.DRIFT if "(system)" not in d], [w for w, _ in drift.BLIND]

TRACKED = {"moses-pull.path": "path\n", "moses-pull.service": "pull\n", "moses-deadman.service": "%U\n", "moses-deadman.timer": "t\n",
           "moses-drift.service": "%U drift\n"}
print("units the agent account runs are checked against its own copy")
d, b = _units_world(TRACKED, {"moses-drift.service": "%U drift\n", "moses-deadman.service": "1000\n",
                              "moses-deadman.timer": "t\n"}, moved=("moses-deadman.timer",))
check("a unit only the agent has is not 'not installed', and a switched-off leftover is not drift",
      not d and not b, f"drift={d} blind={b}")
d, _ = _units_world({**TRACKED, "moses-pull.service": "pull, edited by hand\n"}, {"moses-drift.service": "%U drift\n"})
check("the agent's copy differing from the repo is drift, and names whose copy",
      any("moses-pull.service" in x and "moses's copy" in x for x in d), str(d))
d, _ = _units_world(TRACKED, {"moses-drift.service": "1000 drift\n"})
check("a unit both accounts have: the operator's live copy is still checked", any("moses-drift.service" in x for x in d), str(d))
d, _ = _units_world({**TRACKED, "moses-secret.timer": "x\n"}, {})
check("a unit the agent runs that the repo does not track is said", any("moses-secret.timer" in x for x in d), str(d))
d, b = _units_world(TRACKED, {}, report="none")
check("no report: said as blind, and the units are reported as before", b and any("moses-pull.service" in x for x in d), f"{d} {b}")
d, b = _units_world(TRACKED, {}, report="old")
check("an old report is not trusted", b and any("moses-pull.service" in x for x in d), f"{d} {b}")

# ── The operator's own Claude login (2026-11-13) ─────────────────────────────────────────────────────
# It was signed out from 2026-11-09 and the only sign was a weekly job's raw error four days later.
print("the operator's own Claude login")
def _login(doc):
    w = Path(_tf.mkdtemp(prefix="drift-login-"))
    if doc is not None:
        (w / ".credentials.json").write_text(_j.dumps({"claudeAiOauth": doc}))
    saved = os.environ.get("CLAUDE_CONFIG_DIR"); os.environ["CLAUDE_CONFIG_DIR"] = str(w)
    drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
    try:
        drift.check_operator_login()
    finally:
        os.environ.pop("CLAUDE_CONFIG_DIR") if saved is None else os.environ.__setitem__("CLAUDE_CONFIG_DIR", saved)
        _sh.rmtree(w, ignore_errors=True)
    return [x for x, _ in drift.DRIFT], [d for _, d in drift.DRIFT], list(drift.AGREED)
ms = lambda days: int((_t.time() + days * 86400) * 1000)
what, detail, ok = _login({"accessToken": "", "refreshToken": "", "expiresAt": 0, "refreshTokenExpiresAt": ms(19)})
check("emptied tokens (what the CLI leaves after a failed refresh) read as signed out, with the fix",
      any("signed out" in x for x in what) and any("claude auth login" in d for d in detail), f"{what} {detail}")
what, _, _ = _login({"refreshToken": "r" * 20, "refreshTokenExpiresAt": ms(-1)})
check("a lapsed refresh token reads as signed out", any("signed out" in x for x in what), str(what))
what, _, _ = _login({"refreshToken": "r" * 20, "refreshTokenExpiresAt": ms(1)})
check("one that lapses within three days is said early", any("lapses soon" in x for x in what), str(what))
what, _, ok = _login({"refreshToken": "r" * 20, "refreshTokenExpiresAt": ms(20)})
check("a good login is agreed, not drift", not what and ok, f"{what} {ok}")
what, _, ok = _login(None)
check("an account that never signed in is left alone", not what and not ok, f"{what} {ok}")

print(f"\n  {len(fails)} failed" if fails else "\n  all good")
sys.exit(1 if fails else 0)
