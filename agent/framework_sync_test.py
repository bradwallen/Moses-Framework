#!/usr/bin/env python3
"""framework_sync_test — moses-framework-sync's refusals, and moses_env's rules, each watched failing.

    ~/moses-venv/bin/python agent/framework_sync_test.py

Everything runs against throwaway git repositories in a temp directory: the real framework checkout and
the operator's settings are never touched. The framework side gets a stand-in secret scanner with the
same contract as tools/scan-secrets.sh (exit non-zero on a staged secret), so the refusal path is
exercised without depending on another repository being present.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SYNC = HERE / "moses-framework-sync"
fails = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global fails
    print(f"  {'PASS' if cond else 'FAIL'}  {label}" + (f"  —  {detail}" if detail and not cond else ""))
    if not cond:
        fails += 1


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def new_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "config", "user.email", "t@t.test")
    git(path, "config", "user.name", "t")
    return path


def commit_all(repo: Path) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "x", "--allow-empty")


SCANNER = """#!/usr/bin/env bash
# Stand-in with tools/scan-secrets.sh's contract: a staged file containing a token shape fails.
if git diff --cached --name-only -z | xargs -0 -r grep -l 'xoxb-1111111111-2222222222-' 2>/dev/null | grep -q .; then
  echo "SECRET"; exit 1; fi
exit 0
"""


CHECKER = """#!/usr/bin/env bash
# Stand-in with tools/check-portability.sh's contract: --selftest exits non-zero when broken, --counts
# prints category<TAB>count. Here one category: lines naming PERSONA_LITERAL in tracked files.
cd "$(git rev-parse --show-toplevel)"
case "$1" in
  --selftest) [ -e tools/SELFTEST_BROKEN ] && exit 1; exit 0 ;;
  --counts) n=$(git ls-files | grep -v '^tools/' | xargs -r grep -h PERSONA_LITERAL 2>/dev/null | grep -v '^#' | wc -l)
            printf 'persona-names\t%d\n' "$n" ;;
esac
"""


def world(tmp: Path, extra_map: str = "") -> tuple[Path, Path]:
    """An instance tree (with this checkout's sync script and map rules) and a framework checkout."""
    inst = new_repo(tmp / "inst")
    (inst / "agent").mkdir()
    shutil.copy2(SYNC, inst / "agent" / "moses-framework-sync")
    for i in range(55):   # past the script's "this checkout looks wrong" floor
        (inst / "agent" / f"m{i}.py").write_text(f"x = {i}\n")
    (inst / "agent" / "roster.json").write_text("{}\n")
    (inst / "framework.map").write_text(
        "framework.map  private  lists what is private\n"
        "agent/roster.json  private  the live roster\n" + extra_map + "agent/*  ship\n")
    commit_all(inst)
    fw = new_repo(tmp / "fw")
    (fw / "tools").mkdir()
    (fw / "tools" / "scan-secrets.sh").write_text(SCANNER)
    (fw / "tools" / "scan-secrets.sh").chmod(0o755)
    (fw / "tools" / "check-portability.sh").write_text(CHECKER)
    (fw / "tools" / "check-portability.sh").chmod(0o755)
    (fw / "tools" / "portability-baseline").write_text("# limits\npersona-names\t0\n")
    (fw / "README.md").write_text("framework's own\n")
    (fw / "agent").mkdir()
    (fw / "agent" / "gone.py").write_text("stale\n")
    commit_all(fw)
    return inst, fw


def run(inst: Path, fw: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(inst / "agent" / "moses-framework-sync"), "--framework", str(fw), *args],
                          capture_output=True, text=True)


print("moses-framework-sync")
with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t))
    r = run(inst, fw, "--check")
    check("--check reports drift as exit 1, and names the gap", r.returncode == 1 and "behind" in r.stdout, r.stdout + r.stderr)
    r = run(inst, fw)
    check("a sync succeeds", r.returncode == 0, r.stderr)
    check("a shipped file is copied byte for byte", (fw / "agent" / "m7.py").read_text() == "x = 7\n")
    check("a private file is NOT copied", not (fw / "agent" / "roster.json").exists())
    check("the map itself is not copied", not (fw / "framework.map").exists())
    check("a framework file this tree no longer ships is removed", not (fw / "agent" / "gone.py").exists())
    check("the framework's own files are left alone", (fw / "README.md").read_text() == "framework's own\n")
    check("nothing is committed — the change waits in the framework's index",
          "agent/m7.py" in git(fw, "diff", "--cached", "--name-only"))
    commit_all(fw)
    r = run(inst, fw, "--check")
    check("once synced, --check says in step (exit 0)", r.returncode == 0, r.stdout + r.stderr)

    (fw / "README.md").write_text("edited, not committed\n")
    r = run(inst, fw)
    check("a framework with uncommitted work is refused (exit 2), so nothing is buried",
          r.returncode == 2 and "uncommitted" in r.stderr, r.stderr)
    git(fw, "checkout", "-q", "--", "README.md")

    # Assembled at run time: written out whole, this line was itself refused by the framework's real
    # scanner on the first sync (2026-09-21) — the guard doing its job on its own test.
    fake = "xox" + "b-1111111111-2222222222-" + "abcdefghijklmnopqrst"
    (inst / "agent" / "leak.py").write_text(f'TOKEN = "{fake}"\n')
    commit_all(inst)
    r = run(inst, fw)
    check("a shipped file the framework's scanner rejects stops the sync (exit 2)",
          r.returncode == 2 and "secret scanner" in r.stderr, r.stderr)
    check("…and nothing from that run is left behind in the framework",
          not (fw / "agent" / "leak.py").exists() and not git(fw, "status", "--porcelain").strip(),
          git(fw, "status", "--porcelain"))

with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t))
    (fw / ".gitignore").write_text("agent/m3.py\n")
    commit_all(fw)
    r = run(inst, fw)
    check("a shipped file the framework's .gitignore excludes stops the sync, by name (exit 2)",
          r.returncode == 2 and "agent/m3.py" in r.stderr, r.stderr)
    check("…and leaves no ignored copy behind, where nothing would ever notice it",
          not (fw / "agent" / "m3.py").exists() and not git(fw, "status", "--porcelain").strip())

with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t))
    (inst / "stray.txt").write_text("no rule covers me\n")
    commit_all(inst)
    r = run(inst, fw, "--check")
    check("a file no line of the map covers stops even --check (exit 2), by name",
          r.returncode == 2 and "stray.txt" in r.stderr, r.stderr)

with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t), extra_map="agent/m1.py  private\n")
    r = run(inst, fw, "--check")
    check("a private line with no reason is refused", r.returncode == 2 and "no reason" in r.stderr, r.stderr)

with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t), extra_map="agent/m1.py  ship  because it is useful\n")
    r = run(inst, fw, "--check")
    check("a ship line carrying a reason instead of a path is refused",
          r.returncode == 2 and "not a destination path" in r.stderr, r.stderr)


print("\nframework.scrub — the operator's names never reach the framework")
SCRUB_MAP = "framework.scrub  private  this operator's names\n"
SCRUB_RULES = ("# test rules\n"
               "text    10.9.8.7            100.64.0.1\n"
               "text    one.realname.test   dashboard.example.com\n"
               "domain  realname.test       example.com\n")
with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t), extra_map=SCRUB_MAP)
    (inst / "framework.scrub").write_text(SCRUB_RULES)
    (inst / "agent" / "hosts.py").write_text(
        'API = "https://api.realname.test/v1"\nAPEX = "RealName.Test"\n'
        'ONE = "one.realname.test"\nIP = "10.9.8.7"\nOTHER = "notrealname.test"\n')
    commit_all(inst)
    r = run(inst, fw)
    out = (fw / "agent" / "hosts.py").read_text() if (fw / "agent" / "hosts.py").exists() else ""
    check("a sync with names to rewrite succeeds", r.returncode == 0, r.stderr)
    check("a subdomain keeps its label on the generic domain", 'API = "https://api.example.com/v1"' in out, out)
    check("the apex is rewritten whatever its case", 'APEX = "example.com"' in out, out)
    check("a text rule wins over its domain's rule", 'ONE = "dashboard.example.com"' in out, out)
    check("an exact string is rewritten", 'IP = "100.64.0.1"' in out, out)
    check("a different domain that merely ends the same is left alone", 'OTHER = "notrealname.test"' in out, out)
    check("the operator's own copy keeps its real names",
          "api.realname.test" in (inst / "agent" / "hosts.py").read_text())
    check("the rules file itself is not copied", not (fw / "framework.scrub").exists())
    commit_all(fw)
    r = run(inst, fw, "--check")
    check("after a rewrite, --check still says in step (it compares the rewritten bytes)",
          r.returncode == 0, r.stdout + r.stderr)

    # A framework-owned file naming the operator: the sync does not rewrite those, so it must refuse.
    (fw / "README.md").write_text("Reach it at portal.realname.test\n")
    commit_all(fw)
    r = run(inst, fw, "--check")
    check("--check names a framework-owned file that names the operator (exit 1), by file and line",
          r.returncode == 1 and "README.md:1" in r.stdout, r.stdout + r.stderr)
    (inst / "agent" / "m2.py").write_text("x = 'changed'\n")
    commit_all(inst)
    r = run(inst, fw)
    check("…and a sync refuses before copying anything (exit 2)",
          r.returncode == 2 and "README.md:1" in r.stderr and (fw / "agent" / "m2.py").read_text() == "x = 2\n",
          r.stderr)

with tempfile.TemporaryDirectory() as t:
    # Watch the post-copy guard fail on its own: a rule that cannot rewrite what it forbids (the real
    # name split by markup) leaves a trace, and the whole run is undone.
    inst, fw = world(Path(t), extra_map=SCRUB_MAP)
    (inst / "framework.scrub").write_text("text  secret-host-7  generic-host\n")
    (inst / "agent" / "m4.py").write_text("H = 'SECRET-HOST-7'\n")   # caught: rules ignore case
    commit_all(inst)
    r = run(inst, fw)
    check("a name in another case is still rewritten", r.returncode == 0 and "generic-host" in
          (fw / "agent" / "m4.py").read_text(), r.stderr)
    commit_all(fw)
    (inst / "framework.scrub").write_text("text  secret-host-7  generic-host\ndomain  realname.test  example.com\n")
    (inst / "agent" / "m5.py").write_text("H = 'secret-host-7'\n")
    commit_all(inst)
    # Break the rewrite in a copy of the script, so the forbidden scan is the only thing left standing.
    broken = (inst / "agent" / "moses-framework-sync").read_text().replace(
        "        text = pat.sub(generic, text)\n", "        pass\n")
    assert broken != (inst / "agent" / "moses-framework-sync").read_text(), "the rewrite line moved — update this test"
    (inst / "agent" / "moses-framework-sync").write_text(broken)
    commit_all(inst)
    r = run(inst, fw)
    check("with the rewrite disabled, the forbidden scan stops the sync, by file and line (exit 2)",
          r.returncode == 2 and "agent/m5.py:1" in r.stderr, r.stderr)
    check("…and nothing from that run is left behind",
          (fw / "agent" / "m5.py").read_text() == "x = 5\n" and not git(fw, "status", "--porcelain").strip(),
          git(fw, "status", "--porcelain"))

with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t), extra_map=SCRUB_MAP)
    (inst / "framework.scrub").write_text("domain  realname.test  realname.test.example.com\n")
    commit_all(inst)
    r = run(inst, fw, "--check")
    check("a generic name that still contains the real one is refused", r.returncode == 2 and "still contains" in r.stderr,
          r.stderr)

print("\nword rules — the operator's name, servers and agents, in prose, identifiers and paths")
# The names are written with a "~" inside (stripped by n()), because this file ships too: written whole,
# the public copy's own sync would rewrite the fixtures it is meant to test (2026-11-27, first full run).
def n(s: str) -> str:
    return s.replace("~", "")

WORD_RULES = n("word  Br~ad      the operator\n"
              "word  Re~serve   the server\n"
              "word  Kn~ight    Builder\n"
              "word  kn~ight    builder\n"
              "word  KN~IGHT    BUILDER\n"
              "word  Bi~g+Pipe  Finance\n")
with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t), extra_map=SCRUB_MAP)
    (inst / "framework.scrub").write_text(WORD_RULES)
    (inst / "agent" / "prose.py").write_text(n(
        "# Br~ad said so. Ask Br~ad first.\n"
        "# WHY (Br~ad, 2026-10-10): Reserved capacity on Re~serve, and the Re~serve box.\n"
        "TOOL = 'moses_kn~ight_start'\nJOB = Kn~ightJob()\nVAR = 'MOSES_KN~IGHT_TARGET'\n"
        "# knights of old, Bradley, and Bi~g Pipe's report.\n"
        'ROW = "INCLUDES\\tBr~ad\'s own trip\\nRe~serve"\n'))
    (inst / "agent" / n("kn~ight-run")).write_text("echo run\n")
    commit_all(inst)
    (fw / "agent" / n("kn~ight-run")).write_text("echo run\n")   # published under the old name before
    commit_all(fw)
    r = run(inst, fw)
    out = (fw / "agent" / "prose.py").read_text() if (fw / "agent" / "prose.py").exists() else ""
    check("a sync with word rules succeeds", r.returncode == 0, r.stderr)
    check("a name opening a sentence gets a capitalized generic", "# The operator said so. Ask the operator first." in out, out)
    check("a name mid-sentence keeps the generic's own case", "WHY (the operator, 2026-10-10)" in out, out)
    check("a longer word that merely starts with the name is left alone", "Reserved capacity on the server" in out, out)
    check("an article in front is not doubled", "and the server box" in out and "the the" not in out, out)
    check("an identifier is rewritten where the name is glued to _ or a capital",
          "'moses_builder_start'" in out and "BuilderJob()" in out and "'MOSES_BUILDER_TARGET'" in out, out)
    check("a plural or another name sharing the letters is left alone", "knights of old, Bradley" in out, out)
    check("a two-word name is one rule", "and Finance's report" in out, out)
    check("a name right after a string escape (\\t, \\n) is still a word",
          'ROW = "INCLUDES\\tthe operator\'s own trip\\nthe server"' in out, out)
    check("a shipped path is renamed by the same rules", (fw / "agent" / "builder-run").is_file()
          and not (fw / "agent" / n("kn~ight-run")).exists())
    check("…and the old path, removed by that same sync, was never reported as a leak", n("kn~ight-run") not in r.stderr, r.stderr)
    commit_all(fw)
    r = run(inst, fw, "--check")
    check("after renaming paths, --check still says in step", r.returncode == 0, r.stdout + r.stderr)

    (fw / "docs").mkdir()
    (fw / "docs" / n("kn~ight.md")).write_text("the builder\n")
    commit_all(fw)
    r = run(inst, fw, "--check")
    check("a framework-owned file whose PATH names the operator is reported", r.returncode == 1 and
          n("docs/kn~ight.md  (its path names kn~ight)") in r.stdout, r.stdout + r.stderr)

with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t), extra_map=SCRUB_MAP)
    (inst / "framework.scrub").write_text(n("allow  LICENSE  Br~ad Allen\nword  Br~ad+Allen  the operator\nword  Br~ad  the operator\n"))
    (inst / "agent" / "credit.py").write_text(n('SYSTEM = "You are Moses, Br~ad Allen\'s agent."\n'))
    (fw / "LICENSE").write_text(n("Copyright 2026 Br~ad Allen\n"))
    commit_all(fw)
    commit_all(inst)
    r = run(inst, fw)
    got = (fw / "agent" / "credit.py").read_text() if (fw / "agent" / "credit.py").exists() else ""
    check("an allowed phrase is a leak nowhere its glob does not cover — a prompt naming the author is rewritten",
          r.returncode == 0 and got == 'SYSTEM = "You are Moses, the operator\'s agent."\n', r.stderr + got)
    check("…while the credit in the file the glob names is not a leak", "LICENSE" not in r.stderr, r.stderr)
    commit_all(fw)
    (fw / "README.md").write_text(n("Written by Br~ad Allen\n"))
    commit_all(fw)
    r = run(inst, fw, "--check")
    check("…and the same phrase in a framework-owned file outside the glob IS reported",
          r.returncode == 1 and "README.md:1" in r.stdout, r.stdout + r.stderr)

with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t), extra_map=SCRUB_MAP)
    (inst / "framework.scrub").write_text(n("word  kn~ight  builder\n"))
    (inst / "agent" / "builder.py").write_text("x = 1\n")
    (inst / "agent" / n("kn~ight.py")).write_text("x = 2\n")
    commit_all(inst)
    r = run(inst, fw, "--check")
    check("two files that would land on one public path stop the sync, naming both (exit 2)",
          r.returncode == 2 and "agent/builder.py" in r.stderr and n("agent/kn~ight.py") in r.stderr, r.stderr)

with tempfile.TemporaryDirectory() as t:
    # Watch it fail: without the trailing guard, "Re~serve" would eat "Reserved".
    inst, fw = world(Path(t), extra_map=SCRUB_MAP)
    (inst / "framework.scrub").write_text(n("word  Re~serve  the server\n"))
    (inst / "agent" / "m6.py").write_text("# Reserved capacity\n")
    broken = (inst / "agent" / "moses-framework-sync").read_text().replace(
        'after = r"(?![a-z])" if real[-1].islower() else r"(?![A-Za-z])"', 'after = ""')
    assert broken != (inst / "agent" / "moses-framework-sync").read_text(), "the word pattern moved — update this test"
    (inst / "agent" / "moses-framework-sync").write_text(broken)
    commit_all(inst)
    run(inst, fw)
    got = (fw / "agent" / "m6.py").read_text() if (fw / "agent" / "m6.py").exists() else ""
    check("MUTANT with no guard after the name: 'Reserved' is mangled (so the guard is what saves it)",
          "serverd" in got.lower(), got)

with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t))
    r = run(inst, fw)
    check("with no rules file, the sync still runs and SAYS nothing is being checked",
          r.returncode == 0 and "neither rewritten nor checked" in r.stderr, r.stderr)


print("\nthe portability ratchet — a sync may only make the framework more portable")
with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t))
    (inst / "agent" / "named.py").write_text('NAME = "PERSONA_LITERAL"\n')
    commit_all(inst)
    r = run(inst, fw)
    check("a sync that RAISES a category is refused (exit 2), naming it and both counts",
          r.returncode == 2 and "persona-names: 0 → 1" in r.stderr, r.stderr)
    check("…and nothing from that run is left behind",
          not (fw / "agent" / "named.py").exists() and not git(fw, "status", "--porcelain").strip(),
          git(fw, "status", "--porcelain"))

with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t))
    (fw / "tools" / "portability-baseline").write_text("# limits\npersona-names\t2\n")
    (fw / "agent" / "m1.py").write_text('A = "PERSONA_LITERAL"\nB = "PERSONA_LITERAL"\n')
    commit_all(fw)
    (inst / "agent" / "m1.py").write_text('A = "PERSONA_LITERAL"\nB = roster_name("ops")\n')
    commit_all(inst)
    r = run(inst, fw)
    base = (fw / "tools" / "portability-baseline").read_text()
    check("a sync that LOWERS a category succeeds and says so", r.returncode == 0 and "lowered" in r.stdout,
          r.stdout + r.stderr)
    check("…the baseline drops to the new count, comments kept", "persona-names\t1" in base and "# limits" in base, base)
    check("…and the lowered baseline is staged with the rest",
          "tools/portability-baseline" in git(fw, "diff", "--cached", "--name-only"))

with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t))
    (fw / "tools" / "SELFTEST_BROKEN").write_text("x\n")
    commit_all(fw)
    r = run(inst, fw)
    check("a checker whose self-test fails stops the sync — its counts mean nothing (exit 2)",
          r.returncode == 2 and "self-test" in r.stderr, r.stderr)

with tempfile.TemporaryDirectory() as t:
    inst, fw = world(Path(t))
    (fw / "tools" / "portability-baseline").unlink()
    commit_all(fw)
    r = run(inst, fw)
    check("no baseline stops the sync and SAYS it could not measure (exit 2)",
          r.returncode == 2 and "could not run" in r.stderr, r.stderr)


print("\nmoses_env — the settings every entry point reads")
PROBE = """
import os, sys, json
sys.path.insert(0, sys.argv[1])
import moses_env as e
print(json.dumps({"home": str(e.HOME), "a": e.setting("T_A", "dflt"), "b": e.setting("T_B", "dflt"),
                  "c": e.setting("T_C", "dflt"), "q": e.setting("T_Q"), "mem": str(e.MEMORY)}))
"""
with tempfile.TemporaryDirectory() as t:
    home = Path(t) / "home"
    (home / ".config" / "moses").mkdir(parents=True)
    (home / ".config" / "moses" / "moses.env").write_text(
        "# comment\nT_A=from-file\nT_B=from-file\nT_Q=\"quoted value\"\nexport T_X=1\nnot a setting\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MOSES_", "T_"))}
    env.update(HOME=str(home), T_B="from-env")
    r = subprocess.run([sys.executable, "-c", PROBE, str(HERE / "lib")], capture_output=True, text=True, env=env)
    import json
    got = json.loads(r.stdout) if r.returncode == 0 else {}
    check("the settings file is read from the operator's home", got.get("a") == "from-file", r.stderr)
    check("the process environment wins over the file", got.get("b") == "from-env")
    check("the caller's default is the last resort", got.get("c") == "dflt")
    check("quotes around a value are removed", got.get("q") == "quoted value")
    check("the memory directory follows the operator's home", got.get("mem") == str(home / ".claude/memory"))

    # The shell half must give the same answers — two readers that disagree are the drift this replaced.
    sh = subprocess.run(["bash", "-c", f'. "{HERE}/lib/moses-env.sh"; printf "%s|%s|%s|%s" "$T_A" "$T_B" "$T_Q" "$MOSES_MEMORY_DIR"'],
                        capture_output=True, text=True, env=env)
    check("moses-env.sh gives the same answers as moses_env.py",
          sh.stdout == f"from-file|from-env|quoted value|{home}/.claude/memory", sh.stdout + sh.stderr)

    # As root with no operator, both halves must STOP rather than guess. Simulated: the check is on
    # euid, so the probe replaces os.geteuid before importing.
    ROOT_PROBE = ("import os, sys; os.geteuid = lambda: 0; sys.path.insert(0, sys.argv[1])\n"
                  "import moses_env\nprint(moses_env.HOME)\n")
    renv = {k: v for k, v in env.items() if k not in ("SUDO_USER", "MOSES_OPERATOR_USER", "MOSES_HOME")}
    r = subprocess.run([sys.executable, "-c", ROOT_PROBE, str(HERE / "lib")], capture_output=True, text=True, env=renv)
    import pwd as _pwd
    if Path("/etc/moses/operator").exists():
        check("as root with no operator (skipped: /etc/moses/operator exists here)", True)
    else:
        want = _pwd.getpwuid(1000).pw_dir
        check("as root with nothing declared, moses_env uses account 1000 — never root's own home",
              r.stdout.strip() == want, r.stdout + r.stderr)
        check("…and SAYS it assumed so, every time", "using account 1000" in r.stderr, r.stderr)
    renv["SUDO_USER"] = _pwd.getpwuid(os.getuid()).pw_name
    r = subprocess.run([sys.executable, "-c", ROOT_PROBE, str(HERE / "lib")], capture_output=True, text=True, env=renv)
    check("as root under sudo, the person who ran sudo is the operator, silently",
          r.stdout.strip() == _pwd.getpwuid(os.getuid()).pw_dir and not r.stderr.strip(), r.stdout + r.stderr)

print("\n" + ("all good" if not fails else f"{fails} failed"))
sys.exit(1 if fails else 0)
