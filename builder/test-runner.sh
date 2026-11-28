#!/usr/bin/env bash
# test-runner.sh — pins the two bugs that wedged Builder on 2026-08-08.
#
#   /home/operator/Projects/moses/builder/test-runner.sh        (free: no model calls, no pushes, seconds to run)
#
# These are regression tests for failures that had ALREADY shipped, so each asserts the BEHAVIOR,
# never the declaration. That distinction is the whole point:
#
#   BUG 1 — the brief was built as a double-quoted bash string. Prose containing quotes ("Write
#           None." …) terminated it early, so words from the spec ran as COMMANDS, $brief came out
#           unbound, and set -u killed the launch mid-flight. Content that looks like syntax must
#           never reach a parser. The test hands Builder a task full of shell metacharacters and
#           demands it come back byte-for-byte.
#
#   BUG 2 — the job record said "running" for 66 minutes with no process behind it: the record was
#           written before the worker existed, and nothing ever checked liveness. `doctor` printed
#           "wall-clock ceiling 60 min" the whole time, a claim nobody had exercised. The tests
#           below actually kill a job and actually reconcile a phantom.
#
# test-guards.sh covers the permission boundary; this covers the runner mechanics.

set -uo pipefail
. "$(dirname "$(readlink -f "$0")")/lib/sandbox.sh"; sandbox_use_stand_in_if_nested
# INSIDE BUILDER'S GATE SANDBOX (2026-11-04) two kinds of check here cannot run: reaching the real push
# targets (no network) and reading the live memory corpus (no home directory). They are said as
# skipped, by name, and covered outside: `builder doctor` (Health, daily) reaches every push target,
# and relevant-notes-selftest (moses-gate-selftest, weekly) runs against the live corpus. The suite's
# other jobs get an empty corpus, so "no note matched" stays distinguishable from "could not look".
IN_GATE_SANDBOX=${BUILDER_SANDBOX:-}
if [ -n "$IN_GATE_SANDBOX" ]; then
    MOSES_MEMORY_DIR=$(mktemp -d "${TMPDIR:-/tmp}/builder-empty-corpus.XXXXXX"); export MOSES_MEMORY_DIR
fi
. "$(dirname "$(readlink -f "$0")")/../agent/lib/moses-env.sh"   # whose home, where Moses lives, the operator's settings

BUILDER=$MOSES_ROOT/builder/bin/builder
# ABSOLUTE, because this script does not cd to its own directory and the headline checks below
# read the runner from disk. They used a relative "bin/builder-run", so run from anywhere but
# builder/ they read NOTHING — two of them failed with an empty string, and the third PASSED,
# because `grep -q` on a missing file returns non-zero and fell into its own else branch. A
# check that reports ok when it could not open the file is the portability checker again.
RUN="${BUILDER}-run"
# THIS SUITE GETS ITS OWN JOB RECORD, and nothing it does is visible in the real one.
#
# These jobs run a FAKE agent — `sleep`, not the model — so they cost nothing. They were still being
# written to builder/jobs, where they counted against the real daily ceiling and sat in the history
# The operator reads: six runs left 40 entries against a limit of 8, and a genuine start would have been
# refused. The suite's answer had been to raise its own ceiling to 200, which got the suite green and
# left the record dirty — treating the symptom.
#
# Now the record itself is redirected, so the ceiling can stay at its real value and be exercised
# honestly. REAL_JOBS is kept only so the check at the end of this file can prove we never touched it.
REAL_JOBS=$MOSES_ROOT/builder/jobs
JOBS=$(mktemp -d /tmp/builder-test-jobs-XXXXXX)
export BUILDER_JOBS="$JOBS"
# AND IT POSTS NOWHERE. The suite was putting real Builder and Reviewer messages into #product-dev —
# "sleep past the ceiling on purpose", zzz-landing reviews — in the channel the operator reads, looking
# exactly like work. Empty means the existing `-n` guard skips the post; see bin/builder.
export BUILDER_SLACK_CHANNEL=""
_real_before=$(ls -1 "$REAL_JOBS" 2>/dev/null | wc -l)
TARGETS=$MOSES_ROOT/builder/targets

# ONE cleanup, run once. This file used to set a new `trap … EXIT` per section, and each one REPLACED
# the last — so the job directory and earlier scratch trees were never removed once a later section
# had set its own. Everything a section creates is registered here instead.
cleanup=(); scratch_dirs=("$JOBS")
on_exit() {
    local j d
    for j in "${cleanup[@]:-}"; do [ -n "$j" ] && rm -rf "$JOBS/$j"; done
    rm -f "$TARGETS"/zzz-*.env
    for d in "${scratch_dirs[@]:-}"; do [ -n "$d" ] && rm -rf "$d"; done
}
trap on_exit EXIT

# THE SUITE'S OWN TARGET. The job-mechanics checks below (a brief survives the shell, a timeout is
# recorded) do not depend on which repository a job is for, so they run against a throwaway one here
# instead of the operator's real product — which also means they run on a fresh checkout that has no
# product at all. BUILDER_DEFAULT_TARGET points `builder start` at it. The REAL remote is still checked,
# on purpose, in the push-target section.
SUITE=$(mktemp -d /tmp/builder-test-suite-XXXXXX); scratch_dirs+=("$SUITE")
git init -q --bare "$SUITE/remote.git"
git init -q -b main "$SUITE/src"
git -C "$SUITE/src" -c user.email=t@t.test -c user.name=t commit -q --allow-empty -m "suite root"
git -C "$SUITE/src" remote add origin "$SUITE/remote.git"
git -C "$SUITE/src" push -q origin main 2>/dev/null
cat > "$TARGETS/zzz-suite.env" <<SUITE_ENV
KT_DESC="written by test-runner.sh — a throwaway repository, removed on exit"
KT_SOURCE=$SUITE/src
KT_BRANCH=main
KT_PUSH_MODE=branch
KT_GATE=( 'true' )
SUITE_ENV
export BUILDER_DEFAULT_TARGET=zzz-suite
pass=0; fail=0

hdr() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()  { printf '  \033[32mPASS\033[0m  %s\n' "$*"; pass=$((pass+1)); }
bad() { printf '  \033[31mFAIL\033[0m  %s\n' "$*"; fail=$((fail+1)); }

# Take the job id from the command's OWN OUTPUT, never from "newest directory on disk".
#
# The first version guessed with `ls -1dr | head -1`, and it silently lied: the previous test's
# worker was still alive, so `builder start` refused on the 1/1 concurrency limit, created nothing,
# and the guess returned the PREVIOUS job — which the test then happily asserted against and
# reported a failure that did not exist. A test that cannot tell which object it is examining is
# worse than no test. start_job fails loudly if no job was created.
start_job() {
    local out id
    out=$("$@" 2>&1)
    id=$(printf '%s\n' "$out" | awk '/^started/ {print $2}')
    if [ -z "$id" ]; then
        printf '%s\n' "$out" | sed 's/^/        /' >&2
        return 1
    fi
    printf '%s' "$id"
}

# Block until a job stops running, so the next start is not refused by the concurrency guard.
wait_done() {
    local id="$1" i
    for i in $(seq 1 30); do
        [ "$(cat "$JOBS/$id/status" 2>/dev/null)" = "running" ] || return 0
        sleep 2
    done
    return 1
}

# ── BUG 1: the brief must survive the shell ─────────────────────────────────
hdr "Brief fidelity — a task full of shell metacharacters must arrive intact"

# Every construct that has ever broken a shell string: backticks, command substitution, double and
# single quotes, an apostrophe, a dollar variable, a semicolon, and newlines.
NASTY='Fix the "None." handling; run `date` and $(whoami) safely.
The operator'"'"'s note: $HOME must not expand, and *asterisks* stay literal.
Second line with a trailing quote: "'

job=$(start_job env BUILDER_FAKE_AGENT=1 "$BUILDER" start --acceptance "the job record exists and reaches a terminal status" "$NASTY") || job=""
[ -n "$job" ] && cleanup+=("$job")

if [ -z "$job" ] || [ ! -d "$JOBS/$job" ]; then
    bad "builder start did not create a job at all (output above)"
else
    # task.txt is what was recorded; brief.txt is what the agent actually receives. Both must match
    # the input exactly — comparing only one would miss a corruption introduced by the other.
    if diff -q <(printf '%s\n' "$NASTY") "$JOBS/$job/task.txt" >/dev/null 2>&1; then
        ok "task.txt matches the input byte-for-byte"
    else
        bad "task.txt was mangled:"; diff <(printf '%s\n' "$NASTY") "$JOBS/$job/task.txt" | head -5 | sed 's/^/        /'
    fi

    if [ ! -f "$JOBS/$job/brief.txt" ]; then
        bad "brief.txt was never written — the launch aborted, which is the original bug"
    elif [ "$(sed -n '/^TASK:$/,$p' "$JOBS/$job/brief.txt" | tail -n +2)" = "$NASTY" ]; then
        ok "the TASK section of brief.txt matches byte-for-byte"
    else
        bad "brief.txt's TASK section does not match the input"
        sed -n '/^TASK:$/,$p' "$JOBS/$job/brief.txt" | tail -n +2 | head -5 | sed 's/^/        got: /'
    fi

    # The specific symptom: fragments of the spec executed as commands and landed in stderr.
    if grep -qE "command not found|unbound variable" "$JOBS/$job/stderr.log" 2>/dev/null; then
        bad "shell errors in stderr — something in the brief is still being expanded:"
        grep -E "command not found|unbound variable" "$JOBS/$job/stderr.log" | head -3 | sed 's/^/        /'
    else
        ok "no 'command not found' or 'unbound variable' — nothing was expanded"
    fi
fi

# ── --base and --quiet (2026-10-17): a follow-up starts FROM the held branch ──────────────
# builder-next starts follow-ups and the next piece with these. --base must put the earlier branch's
# commits under the new job's branch (in git, not by Builder copying files), and --quiet must mark the
# job so its start and report are not posted step by step.
if [ -n "$job" ] && wait_done "$job"; then
    btarget=$(cat "$JOBS/$job/target" 2>/dev/null)
    brepo="$MOSES_ROOT/builder/repo/$btarget"
    if git -C "$brepo" rev-parse -q --verify HEAD >/dev/null 2>&1; then
        git -C "$brepo" -c user.email=t@t -c user.name=t commit -q --allow-empty -m "base marker for test-runner" 2>/dev/null
        bsha=$(git -C "$brepo" rev-parse HEAD)
        git -C "$brepo" branch -f zzz-base-test "$bsha" >/dev/null 2>&1
        bjob=$(start_job env BUILDER_FAKE_AGENT=1 "$BUILDER" start --target "$btarget" --base zzz-base-test --quiet \
               --acceptance "the job record exists and reaches a terminal status" "build on the base branch") || bjob=""
        if [ -n "$bjob" ]; then
            cleanup+=("$bjob")
            bbranch=$(cat "$JOBS/$bjob/branch")
            [ "$(cat "$JOBS/$bjob/base" 2>/dev/null)" = zzz-base-test ] \
              && git -C "$brepo" merge-base --is-ancestor "$bsha" "$bbranch" 2>/dev/null \
              && ok "--base starts the job's branch from the held branch, in git" \
              || bad "--base did not put the base branch's commit under the job's branch"
            [ -e "$JOBS/$bjob/quiet" ] && ok "--quiet marks the job so it is not narrated" || bad "--quiet left no mark on the job"
            wait_done "$bjob" || true
        else
            bad "builder start --base --quiet did not start a job (output above)"
        fi
        git -C "$brepo" branch -D zzz-base-test >/dev/null 2>&1
    else
        printf '  skip  --base: no clone for %s to branch from\n' "$btarget"
    fi
fi

# ── BUG 2a: the wall-clock ceiling must actually kill ───────────────────────
hdr "Wall-clock ceiling — the backstop the unattended design leans on"

wait_done "$job" || bad "the fidelity job never finished, so the next start will be refused"

job=$(start_job env BUILDER_FAKE_AGENT=120 BUILDER_TIMEOUT_SEC=5 "$BUILDER" start --acceptance "the job record exists and reaches a terminal status" "sleep past the ceiling on purpose") || job=""
if [ -z "$job" ]; then
    bad "builder start did not create a job (output above)"; st=""; pid=""
else
    cleanup+=("$job")
    pid=$(cat "$JOBS/$job/pid" 2>/dev/null)
    wait_done "$job"
    st=$(cat "$JOBS/$job/status" 2>/dev/null)
fi

if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    bad "the worker is STILL ALIVE past its ceiling — the SIGKILL did not fire"
else
    ok "the worker process is dead"
fi
if [ "$st" = "timeout" ]; then
    ok "the record says 'timeout' — the outcome was written, not just enacted"
else
    bad "the record says '$st', not 'timeout' — a kill nobody records is a kill nobody sees"
fi

# ── BUG 2b: a phantom job must not hold the slot ────────────────────────────
hdr "Liveness — a record claiming 'running' with no process is reconciled, not believed"

phantom="19700101-000000-999999"
mkdir -p "$JOBS/$phantom"; cleanup+=("$phantom")
printf 'running\n'      > "$JOBS/$phantom/status"
printf 'phantom\n'      > "$JOBS/$phantom/task.txt"
printf 'x\n'            > "$JOBS/$phantom/branch"
date +%Y-%m-%dT%H:%M:%S%z > "$JOBS/$phantom/started"
# No pid file at all — exactly the state job 20260808-141955-3205674 was left in.

"$BUILDER" doctor >/dev/null 2>&1     # any command reconciles
st=$(cat "$JOBS/$phantom/status")
if [ "$st" = "orphaned" ]; then
    ok "reconciled to 'orphaned' instead of being trusted"
else
    bad "still '$st' — a phantom job would keep holding the 1/1 concurrency slot"
fi

# NOT `doctor | grep -q`. Under `set -o pipefail`, grep -q exits the moment it matches, closing the
# pipe; doctor then dies of SIGPIPE (141) and the PIPELINE reports failure even though the pattern
# matched perfectly. That produced a red "the slot is still held" for a slot that was free — a test
# failing for a reason with nothing to do with what it tests. Match against a captured string.
doc=$("$BUILDER" doctor 2>/dev/null)
if [[ "$doc" =~ jobs\ running[[:space:]]+0\ / ]]; then
    ok "the concurrency slot is free, so Builder is not wedged"
else
    bad "the slot is still held by a job with no process behind it"
fi

# ── BUG 3: the push target must be REACHABLE, not merely configured ─────────
hdr "Push target — the remote must authenticate before an hour of work depends on it"

# Builder built the /features page, went green on 231 tests, and only THEN failed with "could not
# read Username for 'https://github.com'". guards.env had rewritten the operator's SSH origin into an https
# URL, and nothing on the server can authenticate over https — no gh, no credential helper, no token.
# The end-to-end proof missed it completely because it pushed to a LOCAL BARE REPO, which needs no
# credentials at all. Proving the sequence is not proving the connection.
# REAL targets only: the suite's own throwaway targets (zzz-*) would pass without any credentials,
# which is exactly the blindness described above.
real_targets=$(ls "$TARGETS"/*.env 2>/dev/null | xargs -r -n1 basename | sed 's/\.env$//' | grep -v '^zzz-' || true)
if [ -n "$IN_GATE_SANDBOX" ]; then
    echo "  skip  doctor reaching every real push target — no network inside the gate sandbox; builder doctor checks it daily"
elif [ -z "$real_targets" ]; then
    bad "COULD NOT CHECK a real push target — none is registered in $TARGETS (see its README.md)"
else
    unreachable=""
    for t in $real_targets; do
        sect=$(printf '%s\n' "$doc" | awk -v t="$t" '$0 == "  target: "t {on=1; next} /^  target: / {on=0} on')
        [[ "$sect" =~ push\ target.*reachable ]] || unreachable="$unreachable $t"
    done
    if [ -z "$unreachable" ]; then
        ok "doctor reaches every real target's remote (a live ls-remote, not a printed URL): $(echo $real_targets)"
    else
        bad "doctor cannot reach the push target of:$unreachable — a green build would build, then fail to land:"
        printf '%s\n' "$doc" | grep -A2 "push target" | sed 's/^/        /'
    fi
fi

# ── The daily ceiling must actually refuse ──────────────────────────────────
hdr "Daily ceiling — the limit that keeps Builder from spending the day's allowance"

# Tested by setting it, not by trusting the number that `doctor` prints. Raising the ceiling for the
# rest of this suite is what makes these tests free; that is only safe if the ceiling still works.
out=$(BUILDER_MAX_PER_DAY=0 "$BUILDER" start --acceptance "the job record exists and reaches a terminal status" "build something reasonable and testable" 2>&1)
if [[ "$out" == *"jobs already today"* ]] || [[ "$out" == *"max 0"* ]]; then
    ok "a start is refused once the daily ceiling is reached"
else
    bad "the daily ceiling did not refuse a start: $out"
fi

# ── The target registry: refuse by name, and land where the registry says ───
hdr "Target registry — Builder works on repositories that are written down, and only those"

# An unknown name must be refused AND must say what the alternatives are. A bare "unknown target" is
# how an agent ends up guessing at a name, and Moses reaches Builder through a tool call where a
# guess costs a whole job.
out=$("$BUILDER" start --target nope --acceptance "the job record exists and reaches a terminal status" "build something reasonable and testable" 2>&1)
if [[ "$out" == *"no such target 'nope'"* ]] && [[ "$out" == *zzz-suite* ]]; then
    ok "an unregistered target is refused by name, and the refusal lists the real ones"
else
    bad "an unregistered target was not cleanly refused: $out"
fi

# A target file that is present but wrong must fail at load, not at push. The push is an hour of
# The operator's Pro allowance later, and by then the work exists and cannot land.
cat > "$TARGETS/zzz-broken.env" <<'BROKEN'
KT_DESC="deliberately malformed, written by test-runner.sh"
KT_SOURCE="$MOSES_ROOT"   # any real checkout; the malformed line below is what is under test
KT_BRANCH=master
KT_PUSH_MODE=whatever
KT_GATE=( 'true' )
BROKEN
out=$("$BUILDER" start --target zzz-broken --acceptance "the job record exists and reaches a terminal status" "build something reasonable and testable" 2>&1)
if [[ "$out" == *"KT_PUSH_MODE must be"* ]]; then
    ok "a malformed target is refused at load, before any work is done"
else
    bad "a target with an invalid landing mode was accepted: $out"
fi

# Same for a target with no objective check. "No gate" must never quietly mean "everything ships".
cat > "$TARGETS/zzz-broken.env" <<'BROKEN'
KT_DESC="deliberately gateless, written by test-runner.sh"
KT_SOURCE="$MOSES_ROOT"   # any real checkout; the malformed line below is what is under test
KT_BRANCH=master
KT_PUSH_MODE=direct
BROKEN
out=$("$BUILDER" start --target zzz-broken --acceptance "the job record exists and reaches a terminal status" "build something reasonable and testable" 2>&1)
if [[ "$out" == *"no KT_GATE"* ]]; then
    ok "a target with no gate is refused — no gate never means everything ships"
else
    bad "a gateless target was accepted: $out"
fi
rm -f "$TARGETS/zzz-broken.env"

# ── The demarcation, end to end ─────────────────────────────────────────────
hdr "Landing mode — branch-mode work must NOT reach the mainline"

# This is the whole reason the registry exists rather than a flag, so it is proven against real git
# rather than by reading the script. A scratch repo stands in for Moses: green work must arrive as a
# branch, and the mainline must be byte-for-byte where it was.
scratch=$(mktemp -d /tmp/builder-landing-XXXXXX)
(
  set -e
  git -C "$scratch" init -q -b main src
  cd "$scratch/src"
  git config user.email t@t; git config user.name t
  echo one > file.txt; git add file.txt; git commit -qm one
) || bad "could not build the scratch repo"
before=$(git -C "$scratch/src" rev-parse main)

cat > "$TARGETS/zzz-landing.env" <<LANDING
KT_DESC="scratch target, written by test-runner.sh"
KT_SOURCE=$scratch/src
KT_BRANCH=main
KT_PUSH_MODE=branch
KT_PUSH_REMOTE=$scratch/src
KT_PREP=()
KT_GATE=( 'true' )
LANDING
scratch_dirs+=("$scratch")

# Provision the clone the way `builder start` does, then put a commit on a work branch and hand it
# straight to the runner with the fake agent — no model, no spend, real git.
clone="$scratch/clone"
git clone -q --no-hardlinks "$scratch/src" "$clone"
git -C "$clone" remote remove origin
git -C "$clone" fetch -q "$scratch/src" main
git -C "$clone" checkout -q --detach FETCH_HEAD
git -C "$clone" checkout -q -B builder/scratch-test
git -C "$clone" config user.email t@t; git -C "$clone" config user.name t
echo two >> "$clone/file.txt"
git -C "$clone" commit -qam "work from a fake agent"

jd=$(mktemp -d /tmp/builder-landing-job-XXXXXX)
BUILDER_FAKE_AGENT=1 "$MOSES_ROOT/builder/bin/builder-run" "$jd" "$clone" builder/scratch-test zzz-landing >/dev/null 2>&1

after=$(git -C "$scratch/src" rev-parse main)
landed=$(git -C "$scratch/src" rev-parse --verify -q refs/heads/builder/scratch-test || true)
if [ -n "$landed" ] && [ "$before" = "$after" ]; then
    ok "green branch-mode work arrived as builder/scratch-test and main did not move"
elif [ "$before" != "$after" ]; then
    bad "BRANCH-MODE WORK LANDED ON THE MAINLINE — the demarcation is not holding"
else
    bad "nothing was pushed at all; the gate or the push failed: $(cat "$jd/summary" 2>/dev/null)"
fi
rm -rf "$jd"
rm -f "$TARGETS/zzz-landing.env"; rm -rf "$scratch"

# ── A job that changes prep gets prep before its gate (2026-10-17) ───────────
hdr "Prep again — a job that changes what prep installs is gated with it installed"

# The first GIS job wrote a prep.sh that installs TypeScript; prep had already run (the placeholder),
# the type check found nothing, and tested work never reached a branch. Here prep.sh is what the gate
# needs: the fake job adds a prep.sh that writes installed.flag, and the gate checks for it.
scratch3=$(mktemp -d /tmp/builder-prep-XXXXXX)
(
  set -e
  git -C "$scratch3" init -q -b main src
  cd "$scratch3/src"
  git config user.email t@t; git config user.name t
  echo one > file.txt; git add file.txt; git commit -qm one
) || bad "could not build the scratch repo"
cat > "$TARGETS/zzz-prep.env" <<PREPT
KT_DESC="scratch target, written by test-runner.sh"
KT_SOURCE=$scratch3/src
KT_BRANCH=main
KT_PUSH_MODE=branch
KT_PUSH_REMOTE=$scratch3/src
KT_PREP=( '[ ! -x ./prep.sh ] || ./prep.sh' )
KT_GATE=( 'test -f installed.flag' )
PREPT
clone3="$scratch3/clone"
git clone -q --no-hardlinks "$scratch3/src" "$clone3"
git -C "$clone3" remote remove origin
git -C "$clone3" fetch -q "$scratch3/src" main
git -C "$clone3" checkout -q --detach FETCH_HEAD
git -C "$clone3" checkout -q -B builder/prep-test
git -C "$clone3" config user.email t@t; git -C "$clone3" config user.name t
printf '#!/bin/sh\ntouch installed.flag\n' > "$clone3/prep.sh"; chmod +x "$clone3/prep.sh"
git -C "$clone3" add prep.sh; git -C "$clone3" commit -qm "a prep the gate depends on"
jd3=$(mktemp -d /tmp/builder-prep-job-XXXXXX)
BUILDER_FAKE_AGENT=1 "$MOSES_ROOT/builder/bin/builder-run" "$jd3" "$clone3" builder/prep-test zzz-prep >/dev/null 2>&1
if git -C "$scratch3/src" rev-parse --verify -q refs/heads/builder/prep-test >/dev/null; then
    ok "a job that changes prep.sh is gated after prep runs again, and its work is pushed"
else
    bad "a job that changes prep.sh never had prep re-run before its gate: $(grep -E 'gate=|prep' "$jd3/summary" "$jd3/gate.log" 2>/dev/null | head -3)"
fi
rm -rf "$jd3"; rm -f "$TARGETS/zzz-prep.env"; rm -rf "$scratch3"

# ── An incident is closed only by work that actually landed ─────────────────
hdr "Incident close — nothing shipped means nothing is fixed"

# The dangerous direction is the false close. An incident marked investigated against work that never
# reached anybody is worse than one left open, because the queue then tells everyone it is handled and
# nobody looks again. Green gate is not the test; a completed PUSH is.
scratch2=$(mktemp -d /tmp/builder-incident-XXXXXX)
(
  set -e
  git -C "$scratch2" init -q -b main src
  cd "$scratch2/src"; git config user.email t@t; git config user.name t
  echo one > file.txt; git add file.txt; git commit -qm one
) || bad "could not build the scratch repo"

cat > "$TARGETS/zzz-incident.env" <<INC
KT_DESC="scratch target, written by test-runner.sh"
KT_SOURCE=$scratch2/src
KT_BRANCH=main
KT_PUSH_MODE=branch
KT_PUSH_REMOTE=$scratch2/src
KT_PREP=()
KT_GATE=( 'false' )
INC
scratch_dirs+=("$scratch2")

clone2="$scratch2/clone"
git clone -q --no-hardlinks "$scratch2/src" "$clone2"
git -C "$clone2" remote remove origin
git -C "$clone2" fetch -q "$scratch2/src" main
git -C "$clone2" checkout -q --detach FETCH_HEAD
git -C "$clone2" checkout -q -B builder/incident-test
git -C "$clone2" config user.email t@t; git -C "$clone2" config user.name t
echo two >> "$clone2/file.txt"
git -C "$clone2" commit -qam "work that will not pass the gate"

jd2=$(mktemp -d /tmp/builder-incident-job-XXXXXX)
BUILDER_FAKE_AGENT=1 "$MOSES_ROOT/builder/bin/builder-run" "$jd2" "$clone2" builder/incident-test zzz-incident "inc_fake_12345" >/dev/null 2>&1

summary=$(cat "$jd2/summary" 2>/dev/null)
if printf '%s' "$summary" | grep -q "left OPEN"; then
    ok "a red gate leaves the incident open, and the job says so"
else
    bad "a job that shipped nothing did not report the incident as left open: $summary"
fi
rm -rf "$jd2"

# THE STRUCTURAL GUARANTEE: the agent never holds the credential. Asserted against a brief a real
# `builder start` produced, not against the runner invoked by hand — the runner has the secret by
# design, and checking the wrong artifact would have proved nothing while looking thorough.
if bid=$(BUILDER_FAKE_AGENT=1 start_job "$BUILDER" start --target zzz-incident --acceptance "the job record exists and reaches a terminal status" --incident inc_fake_12345 \
            "fix the thing the incident describes, with a test"); then
    brief="$JOBS/$bid/brief.txt"
    if [ -f "$brief" ] && grep -q "inc_fake_12345" "$brief" \
       && ! grep -qiE 'CRON_SECRET|Authorization|api/incidents/agent|Bearer' "$brief"; then
        ok "the brief names the incident and carries no credential or endpoint"
    else
        bad "the brief either lost the incident id or leaked a way to reach the incident API"
    fi
    if [ "$(cat "$JOBS/$bid/incident" 2>/dev/null)" = "inc_fake_12345" ]; then
        ok "the job records which incident it came from, so the runner can act on it"
    else
        bad "the incident id did not reach the job record"
    fi
    # The framework's procedures reach both briefs (2026-10-14). Asserted on a brief a real `builder
    # start` wrote, by the headings the briefs are built from, so renaming a skill section fails here.
    if grep -qx '### ship-and-report: Before it ships' "$brief" && grep -qx '### watch-it-fail: The procedure' "$brief" \
       && grep -qx '### architecture-diagrams: When to touch it' "$brief"; then
        ok "Builder's brief carries the framework's build procedures"
    else
        bad "Builder's brief is missing a framework procedure section"
    fi
    if grep -qx '### watch-it-fail: When reviewing' "$JOBS/$bid/review-brief.txt"; then
        ok "Reviewer's brief carries the framework's review rules"
    else
        bad "Reviewer's brief is missing the framework's review rules"
    fi
    "$BUILDER" cancel "$bid" >/dev/null 2>&1
    # Watch it fail: no framework, no job. It must refuse for THAT reason, not some other one.
    nofw=$(MOSES_FRAMEWORK=/nonexistent BUILDER_FAKE_AGENT=1 "$BUILDER" start --target zzz-incident \
              --acceptance "x" "a job with no framework to read" 2>&1)
    if printf '%s' "$nofw" | grep -q "framework's procedures"; then
        ok "with no framework to read, Builder refuses to start the job"
    else
        bad "Builder started (or failed for another reason) without the framework: $(printf '%s' "$nofw" | head -1)"
    fi
else
    bad "could not start a job with --incident"
fi
rm -f "$TARGETS/zzz-incident.env"; rm -rf "$scratch2"

# ── The report must say where the work went ─────────────────────────────────
hdr "Slack headline — a branch-mode job must not announce a deploy"

# #product-dev carried a column of "✅ Pushed to `master` → production deploying" for jobs that pushed a
# branch on another target, and for scratch runs that never touched the product. The headline was written
# when the product was the only target and never learned about landing modes — so the one distinction the
# registry exists to record was thrown away in the one place the operator reads.
#
# Asserted against the script's own text because the alternative is posting to a real channel to find
# out. The shapes are what matter: a direct-mode line may promise a deploy, a branch-mode line must
# say the opposite, and neither may be hardcoded.
[ -f "$RUN" ] || { bad "cannot read $RUN — the three headline checks below are watching nothing"; RUN=/dev/null; }
if grep -q 'Pushed to \\`master\\`\* → production deploying' "$RUN"; then
    bad "the success headline is still hardcoded to master/production regardless of target"
else
    ok "the success headline is no longer hardcoded to master/production"
fi

direct_line=$(grep -n 'KT_PUSH_MODE" = direct \]; then' -A 1 "$RUN" | grep 'head=' || true)
branch_line=$(grep -n 'elif \[ "\$pushed" -eq 1 \]; then' -A 1 "$RUN" | grep 'head=' || true)

if printf '%s' "$direct_line" | grep -q 'KT_BRANCH' && printf '%s' "$direct_line" | grep -q 'TARGET'; then
    ok "a direct-mode job names its target and the branch it landed on"
else
    bad "the direct-mode headline does not name the target and branch: $direct_line"
fi

if printf '%s' "$branch_line" | grep -qi 'NOT merged' && printf '%s' "$branch_line" | grep -q 'TARGET'; then
    ok "a branch-mode job says plainly that nothing is live"
else
    bad "the branch-mode headline does not say the work is unmerged: $branch_line"
fi

if printf '%s' "$branch_line" | grep -qi 'deploying'; then
    bad "the branch-mode headline still claims a deploy"
else
    ok "and it does not claim a deploy"
fi

# ── This suite must leave no trace in the real record ───────────────────────
# The isolation above is the fix; this is the thing that watches it. A redirect that silently stops
# working would put fake jobs back into the operator's history and back onto the daily ceiling, and the only
# symptom would be a start refused days later for no visible reason.
hdr "The real job record is untouched"
_real_after=$(ls -1 "$REAL_JOBS" 2>/dev/null | wc -l)
if [ "$_real_before" -eq "$_real_after" ]; then
    ok "no test job was written to $REAL_JOBS ($_real_after entries, unchanged)"
else
    bad "this suite wrote $((_real_after - _real_before)) job(s) into the REAL record — \
BUILDER_JOBS is not being honored"
fi
if [ "$(ls -1 "$JOBS" 2>/dev/null | wc -l)" -gt 0 ]; then
    ok "its jobs went to a temporary record instead"
else
    bad "no jobs landed anywhere — this suite is no longer exercising job creation at all"
fi
# A post is only attempted inside the `-n $chan` guard, and that is the branch that writes
# slack.json. So the absence of that file across every job this suite ran IS the evidence that
# nothing reached the channel — behavior, not a promise in a comment.
_posts=$(find "$JOBS" -name slack.json 2>/dev/null | wc -l)
if [ "$_posts" -eq 0 ]; then
    ok "and nothing was posted to Slack"
else
    bad "$_posts Slack post(s) were made by this suite — BUILDER_SLACK_CHANNEL is not being honored"
fi

hdr "The pre-check — a false premise ends the job before any build (2026-10-01)"
# 6848b820 asked Builder to extend a mechanism that exists in Peer's system, not ours. The scout now
# asks first. BUILDER_FAKE_SCOUT stands in for its answer, so these cost nothing.
job=$(start_job env BUILDER_FAKE_AGENT=1 BUILDER_FAKE_SCOUT='PREMISE_FALSE\nGAP: there is no coverage assertion here' \
      "$BUILDER" start --acceptance "the job reaches a terminal status" "add a skip counter to the coverage assertion") || job=""
[ -n "$job" ] && cleanup+=("$job")
if [ -n "$job" ] && wait_done "$job"; then
    [ "$(cat "$JOBS/$job/status")" = "refused-precheck" ] \
        && ok "a false premise ends the job as refused-precheck" \
        || bad "a false premise did not stop the job (status: $(cat "$JOBS/$job/status"))"
    grep -q "no coverage assertion here" "$JOBS/$job/report.txt" 2>/dev/null \
        && ok "the report is the scout's finding, not an empty build" \
        || bad "the refusal's report does not carry what the code actually holds"
    grep -q "PRE-CHECK" "$JOBS/$job/brief.txt" \
        && bad "a refused job still briefed a builder" || ok "no builder was briefed"
else
    bad "the false-premise job never finished"
fi

job=$(start_job env BUILDER_FAKE_AGENT=1 BUILDER_FAKE_SCOUT='GROUNDED\nFILES: agent/diagnose.py' \
      "$BUILDER" start --acceptance "the job reaches a terminal status" "add a mail probe to the diagnosis") || job=""
[ -n "$job" ] && cleanup+=("$job")
if [ -n "$job" ] && wait_done "$job"; then
    [ "$(cat "$JOBS/$job/status")" != "refused-precheck" ] \
        && ok "a grounded task is built" || bad "a grounded task was refused"
    head -1 "$JOBS/$job/brief.txt" | grep -q "^PRE-CHECK.*GROUNDED" && grep -q "FILES: agent/diagnose.py" "$JOBS/$job/brief.txt" \
        && ok "and Builder's brief opens with what the scout found" \
        || bad "the scout's findings never reached Builder's brief"
else
    bad "the grounded job never finished"
fi

job=$(start_job env BUILDER_FAKE_AGENT=1 BUILDER_FAKE_SCOUT='COULD_NOT_CHECK\nthe check took longer than 240s' \
      "$BUILDER" start --acceptance "the job reaches a terminal status" "add a mail probe to the diagnosis") || job=""
[ -n "$job" ] && cleanup+=("$job")
if [ -n "$job" ] && wait_done "$job"; then
    [ "$(cat "$JOBS/$job/status")" != "refused-precheck" ] \
        && ok "a check that could not run does not block the build" || bad "the scout's own outage blocked a build"
    grep -q "NOT checked against the code" "$JOBS/$job/brief.txt" \
        && ok "but Builder is told it was not checked, and why" \
        || bad "an unchecked task reached Builder looking checked"
else
    bad "the could-not-check job never finished"
fi

hdr "Memory notes — a job note and locked decisions reach both briefs (2026-10-29)"
# These runs load no plugins and are sandboxed away from the corpus, so the runner puts the matching
# notes in the brief. Against the LIVE corpus, like relevant-notes-selftest: renaming the job note
# fails this by name. The cap is raised because these are fake runs that spend nothing, and by
# here the suite has already used the day's real allowance of 8.
job=$(start_job env BUILDER_MAX_PER_DAY=99 BUILDER_FAKE_AGENT=1 BUILDER_FAKE_SCOUT='GROUNDED\nFILES: agent/moses-framework-sync' \
      "$BUILDER" start --acceptance "the job reaches a terminal status" \
      "Sync the public framework: it is 5 files behind this tree. Run agent/moses-framework-sync, read the diff, commit.") || job=""
[ -n "$job" ] && cleanup+=("$job")
if [ -n "$IN_GATE_SANDBOX" ]; then
    echo "  skip  the sync job's note reaching both briefs — the live corpus is not in the gate sandbox; relevant-notes-selftest checks it weekly"
    [ -n "$job" ] && wait_done "$job" >/dev/null
elif [ -n "$job" ] && wait_done "$job"; then
    grep -q "^JOB NOTE job-sync-moses-framework" "$JOBS/$job/brief.txt" && grep -q "moses-framework-sync --check" "$JOBS/$job/brief.txt" \
        && ok "a framework sync briefs Builder with its job note, steps included" \
        || bad "the sync job's note never reached Builder's brief"
    grep -q "^JOB NOTE job-sync-moses-framework" "$JOBS/$job/review-brief.txt" \
        && ok "and Reviewer's review brief carries it too" || bad "the reviewer was not given the job note"
    grep -q "^PRE-CHECK.*GROUNDED" "$JOBS/$job/brief.txt" \
        && ok "the scout's findings are still in the brief" || bad "the notes pushed out the pre-check"
else
    bad "the framework-sync job never finished"
fi

job=$(start_job env BUILDER_MAX_PER_DAY=99 BUILDER_FAKE_AGENT=1 BUILDER_FAKE_SCOUT='GROUNDED\nFILES: agent/diagnose.py' \
      "$BUILDER" start --acceptance "the job reaches a terminal status" "add a mail probe to the diagnosis") || job=""
[ -n "$job" ] && cleanup+=("$job")
if [ -n "$job" ] && wait_done "$job"; then
    grep -q "MEMORY NOTES" "$JOBS/$job/brief.txt" \
        && bad "a task no job note covers was given notes anyway: $(head -c 200 "$JOBS/$job/notes.txt")" \
        || ok "a task no note covers gets no notes block"
else
    bad "the no-notes job never finished"
fi

job=$(start_job env BUILDER_MAX_PER_DAY=99 BUILDER_FAKE_AGENT=1 BUILDER_FAKE_SCOUT='GROUNDED\nFILES: agent/moses-framework-sync' \
      MOSES_MEMORY_DIR=/nonexistent/memory \
      "$BUILDER" start --acceptance "the job reaches a terminal status" \
      "Sync the public framework: it is 5 files behind this tree. Run agent/moses-framework-sync, read the diff, commit.") || job=""
[ -n "$job" ] && cleanup+=("$job")
if [ -n "$job" ] && wait_done "$job"; then
    [ "$(cat "$JOBS/$job/status")" != "failed" ] \
        && ok "a notes lookup that cannot run does not stop the job" || bad "the notes lookup's outage failed the job"
    grep -q "MEMORY NOTES: the lookup could not run" "$JOBS/$job/brief.txt" \
        && ok "but the brief says no note was checked, and why" \
        || bad "a failed lookup reached Builder as silence, which reads as nothing matched"
else
    bad "the broken-lookup job never finished"
fi

hdr "builder-gate — the whole gate as one permitted command (2026-10-01)"
# The brief told Builder to run the gate, and on the Python targets the gate is a loop he may not run.
KG=$MOSES_ROOT/builder/bin/builder-gate
SUITE_CLONE=$MOSES_ROOT/builder/repo/zzz-suite
if [ -d "$SUITE_CLONE/.git" ]; then
    out=$(cd "$SUITE_CLONE" && "$KG" 2>&1); rc=$?
    [ "$rc" -eq 0 ] && grep -q "GATE GREEN" <<<"$out" \
        && ok "inside a Builder clone it runs that target's gate and reports green" \
        || bad "builder-gate did not run the suite's gate (exit $rc): $(tail -1 <<<"$out")"
else
    bad "the suite's clone was never provisioned, so builder-gate could not be exercised"
fi
out=$(cd "$SUITE/src" && "$KG" 2>&1); rc=$?
[ "$rc" -ne 0 ] && grep -q "not a Builder clone" <<<"$out" \
    && ok "in any other repository it refuses, so it cannot be aimed at a gate it does not belong to" \
    || bad "builder-gate ran outside a Builder clone (exit $rc)"
grep -q 'builder/bin/builder-gate)"' "$MOSES_ROOT/builder/guards.env" \
    && ok "and Builder is permitted to run it" || bad "builder-gate is not on Builder's allow list"
grep -q 'builder-gate' "$BUILDER" \
    && ok "and his brief tells him to use it" || bad "the brief still asks for gate commands he cannot run"

# --only (2026-10-29): one file from the gate, with the gate's own command. Job 1993898 spent twenty
# minutes in five whole-gate runs, two of them only to watch one new test fail.
if [ -d "$SUITE_CLONE/.git" ]; then
    cp "$TARGETS/zzz-suite.env" "$SUITE/zzz-suite.env.saved"
    cat >> "$TARGETS/zzz-suite.env" <<'ONLY_ENV'
KT_GATE=(
  'true'
  'fail=0; for t in $(ls zzz-*_check.sh | sort); do [ -z "${GATE_ONLY:-}" ] || [ "${t#./}" = "${GATE_ONLY#./}" ] || continue; case "$t" in zzz-skip_check.sh) echo "== $t — not run here"; continue ;; esac; echo "== $t"; bash "$t" || fail=1; done; exit $fail'
)
ONLY_ENV
    printf 'echo green-ran\n' > "$SUITE_CLONE/zzz-green_check.sh"
    printf 'echo red-ran; exit 1\n' > "$SUITE_CLONE/zzz-red_check.sh"
    printf 'echo skip-ran\n' > "$SUITE_CLONE/zzz-skip_check.sh"
    printf 'not a test\n' > "$SUITE_CLONE/zzz-other.txt"
    out=$(cd "$SUITE_CLONE" && "$KG" --only zzz-green_check.sh 2>&1); rc=$?
    [ "$rc" -eq 0 ] && grep -q "green-ran" <<<"$out" && ! grep -q "red-ran" <<<"$out" \
        && ok "--only runs that one file with the gate's own command, and nothing else" \
        || bad "--only did not run just the one file (exit $rc): $(tail -2 <<<"$out" | tr '\n' ' ')"
    out=$(cd "$SUITE_CLONE" && "$KG" --only ./zzz-red_check.sh 2>&1); rc=$?
    [ "$rc" -eq 1 ] && grep -q "ONE TEST RED" <<<"$out" \
        && ok "a failing file reads red" || bad "a failing file under --only did not read red (exit $rc)"
    out=$(cd "$SUITE_CLONE" && "$KG" --only zzz-skip_check.sh 2>&1); rc=$?
    [ "$rc" -eq 3 ] && ! grep -q "skip-ran" <<<"$out" && grep -q "NOTHING RAN" <<<"$out" \
        && ok "a file the gate skips is not run under --only either, and that is said" \
        || bad "--only ran, or went quiet on, a file the gate skips (exit $rc)"
    out=$(cd "$SUITE_CLONE" && "$KG" --only zzz-other.txt 2>&1); rc=$?
    [ "$rc" -eq 3 ] && grep -q "NOTHING RAN" <<<"$out" \
        && ok "a file the gate does not run is refused as tested-nothing, never green" \
        || bad "--only on a file outside the gate's list read as (exit $rc): $(tail -1 <<<"$out")"
    out=$(cd "$SUITE_CLONE" && "$KG" 2>&1); rc=$?
    [ "$rc" -ne 0 ] && grep -q "green-ran" <<<"$out" && grep -q "red-ran" <<<"$out" \
        && ok "without --only, the same loop still runs every file" \
        || bad "the GATE_ONLY clause changed the whole gate (exit $rc)"
    rm -f "$SUITE_CLONE"/zzz-*_check.sh "$SUITE_CLONE/zzz-other.txt"
    mv "$SUITE/zzz-suite.env.saved" "$TARGETS/zzz-suite.env"
else
    bad "the suite's clone was never provisioned, so --only could not be exercised"
fi
for t in moses moses-framework; do
    grep -q 'GATE_ONLY' "$TARGETS/$t.env" \
        && ok "the $t gate's loops honor --only" || bad "the $t gate has no GATE_ONLY clause, so --only runs nothing there"
done
grep -q 'builder-gate --only:\*)"' "$MOSES_ROOT/builder/guards.env" \
    && ok "Builder is permitted to run --only" || bad "--only is not on Builder's allow list"
grep -q 'builder-gate --only' "$BUILDER" \
    && ok "and his brief tells him about it" || bad "the brief does not mention --only"

hdr "The moses target refreshes Builder's framework clone at job start (2026-10-29)"
# Job 1993898's gate went red because builder/repo/moses-framework was 35 minutes behind the framework
# the live runner uses. Runs the REAL prep line from moses.env against a scratch pair of repositories.
step=$( . "$TARGETS/moses.env"; for s in ${KT_PREP+"${KT_PREP[@]}"}; do case "$s" in *moses-framework*) printf '%s' "$s" ;; esac; done )
if [ -z "$step" ]; then
    bad "moses.env has no prep line that refreshes ../moses-framework"
else
    FW=$(mktemp -d /tmp/builder-test-fw-XXXXXX); scratch_dirs+=("$FW")
    git init -q -b main "$FW/src"
    git -C "$FW/src" -c user.email=t@t.test -c user.name=t commit -q --allow-empty -m A
    mkdir -p "$FW/repo/moses"
    git clone -q "$FW/src" "$FW/repo/moses-framework" && git -C "$FW/repo/moses-framework" remote remove origin
    echo leftover > "$FW/repo/moses-framework/stray.txt"; git -C "$FW/repo/moses-framework" add stray.txt
    git -C "$FW/src" -c user.email=t@t.test -c user.name=t commit -q --allow-empty -m B
    (cd "$FW/repo/moses" && MOSES_FRAMEWORK="$FW/src" bash -c "$step" >/dev/null 2>&1)
    [ "$(git -C "$FW/repo/moses-framework" rev-parse HEAD)" = "$(git -C "$FW/src" rev-parse HEAD)" ] \
        && ok "prep moves the sibling framework clone to the live framework's tip, past a previous job's leftovers" \
        || bad "the sibling framework clone was left at $(git -C "$FW/repo/moses-framework" log --format=%s -1)"
    git -C "$FW/repo/moses-framework" remote | grep -q . \
        && bad "the refresh added a remote to Builder's clone" || ok "and it adds no remote"
fi

# ── Verdict ─────────────────────────────────────────────────────────────────
hdr "Result"
printf '  %d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -gt 0 ] && { echo "  ❌ A regression is live. Leave Builder disabled." >&2; exit 1; }
echo "  ✅ The 2026-08-08 failures are pinned."
