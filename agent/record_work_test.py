#!/usr/bin/env python3
"""The registry hears about every commit without anybody remembering to tell it.

    python3 agent/record_work_test.py

WHY THIS EXISTS (2026-12-02): four projects' code moved for days while their entries did not — every
commit made from a session that never filed it. moses-record-work copies commits in on a timer, and
moses-drift's "code moved, the registry did not" line becomes the alarm for the recorder itself.

Runs the REAL script as a subprocess against a throwaway repo and registry (MOSES_REGISTRY), then
the REAL drift check against the same registry — the seam, not the logic in a scratch shell.
Watch it fail: step 1 is the drift line firing on an unrecorded commit, before the recorder runs.
"""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TMP = Path(tempfile.mkdtemp(prefix="record-work-test-"))
REG = TMP / "projects.json"
REPO = TMP / "repo"
os.environ["MOSES_REGISTRY"] = str(REG)   # before anything imports moses_env

sys.path.insert(0, str(HERE.parent / "mcp"))
import projects  # noqa: E402
projects.REGISTRY = REG

spec = importlib.util.spec_from_loader(
    "moses_drift", importlib.machinery.SourceFileLoader("moses_drift", str(HERE / "moses-drift")))
drift = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drift)
drift.REGISTRY = REG

fails = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}" + ("" if cond else f"  — {detail}"))
    if not cond:
        fails.append(label)


def git(*args, when=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
    subprocess.run(["git", "-C", str(REPO), *args], check=True, capture_output=True, env=env)


def commit(msg, when):
    (REPO / "f").write_text(msg)
    git("add", "f")
    git("commit", "-q", "-m", msg, when=when)


def entry():
    return json.loads(REG.read_text())["projects"][0]


def drift_lines():
    drift.DRIFT.clear(); drift.BLIND.clear(); drift.AGREED.clear()
    drift.check_work_is_recorded()
    return [w for w, _ in drift.DRIFT]


def record():
    env = dict(os.environ, MOSES_REGISTRY=str(REG))
    return subprocess.run([sys.executable, str(HERE / "moses-record-work")],
                          capture_output=True, text=True, env=env)


REPO.mkdir()
git("init", "-q")
commit("first", "2026-01-01T10:00:00")
commit("second: the work nobody filed", "2026-01-02T10:00:00")
REG.write_text(json.dumps({"projects": [{
    "id": "demo", "name": "Demo", "rank": 1, "status": "active", "stage": "building",
    "repo": str(REPO), "last_change": {"at": "2026-01-01T12:00:00", "by": "cli"}}]}))

print("1. before the recorder runs, drift sees the unfiled commit (the alarm works)")
check("drift fires", any("code moved, the registry did not" in w for w in drift_lines()), drift.DRIFT)

print("2. the real script records it")
r = record()
check("exit 0", r.returncode == 0, r.stdout + r.stderr)
e = entry()
check("both commits recorded, newest first",
      [w["subject"] for w in e.get("work", [])] == ["second: the work nobody filed", "first"], e.get("work"))
check("entry stamped by the change", e["last_change"]["at"] > "2026-01-02T10:00:00", e["last_change"])
check("drift is quiet now", not any("code moved" in w for w in drift_lines()), drift.DRIFT)

print("3. a second run with nothing new changes nothing")
stamp = e["last_change"]["at"]
r = record()
check("exit 0", r.returncode == 0, r.stdout + r.stderr)
check("no re-stamp", entry()["last_change"]["at"] == stamp, entry()["last_change"])

print("4. a new commit is added on top, not duplicated")
commit("third", "2026-01-03T10:00:00")
record()
subs = [w["subject"] for w in entry()["work"]]
check("three, no repeats", subs == ["third", "second: the work nobody filed", "first"], subs)

print("5. bad input is refused, not stored")
for bad, why in ([{"sha": "nothex!", "at": "2026-01-01T00:00:00", "subject": "x"}], "hash"), \
                ([{"sha": "abcdef1", "at": "yesterday", "subject": "x"}], "time"), ("x", "shape"):
    try:
        projects.record_work("demo", bad)
        check(f"refuses a bad {why}", False, "accepted")
    except projects.ProjectError:
        check(f"refuses a bad {why}", True)

print("6. a repo that is readable but broken fails the run, and says so")
(REPO / ".git").rename(REPO / "git-gone")
r = record()
check("exit 1", r.returncode == 1, r.stdout)
check("names the project", "demo" in r.stdout, r.stdout)

print()
print(f"{'FAIL' if fails else 'OK'}: {len(fails)} failure(s)")
sys.exit(1 if fails else 0)
