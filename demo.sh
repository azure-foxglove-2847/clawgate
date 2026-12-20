#!/bin/sh
# demo.sh — Live 3-Act ClawGate Demo (OpenClaw + NVIDIA OpenShell)
#
# POSIX sh script intended to run on the target box (Instabox).
# Demonstrates:
#   Act 0: Baseline openshell status & default-deny egress policy summary
#   Act 1: Sandbox-local task (summarize /sandbox/inbox -> /sandbox/out/summary.md)
#   Act 2: External fetch task -> approval request filed, direct curl blocked (403)
#   Act 3: Human approval -> policy hot-reload -> agent retry succeeds ->
#          HTTP POST still blocked (read-only) -> policy reverted
#
# Environment overrides (optional):
#   CLAWGATE_HOME  Path to ClawGate directory (default: /data/home/openclaw-challenge if present, else $HOME/openclaw-challenge)
#   HOME           Home directory containing .openclaw / .config (default: /data/home on Instabox if present)
#   SANDBOX        OpenShell sandbox name (default: clawgate)
#   PAUSE_SHORT    Seconds to pause between steps (default: 2)
#   PAUSE_SECTION  Seconds to pause after section banners (default: 3)

set -eu

# ---------------------------------------------------------------------------
# Environment setup (matches verified Instabox layout)
# ---------------------------------------------------------------------------
if [ -z "${CLAWGATE_HOME:-}" ]; then
    if [ -d /data/home/openclaw-challenge ]; then
        CLAWGATE_HOME="/data/home/openclaw-challenge"
    else
        CLAWGATE_HOME="${HOME:-/data/home}/openclaw-challenge"
    fi
fi

if [ -z "${CLAWGATE_KEEP_HOME:-}" ] && [ "$CLAWGATE_HOME" = "/data/home/openclaw-challenge" ] && [ -d /data/home ]; then
    HOME="/data/home"
fi

PATH="$CLAWGATE_HOME:$CLAWGATE_HOME/host-prefix/bin:$CLAWGATE_HOME/node24/bin:$HOME/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:${PATH:-}"
OPENCLAW_HOME="${OPENCLAW_HOME:-$CLAWGATE_HOME/host-home}"
export HOME CLAWGATE_HOME PATH

SANDBOX="${SANDBOX:-clawgate}"
PAUSE_SHORT="${PAUSE_SHORT:-2}"
PAUSE_SECTION="${PAUSE_SECTION:-3}"

CLAWGATE_EXEC="$CLAWGATE_HOME/clawgate-exec"
APPROVE_BIN="$CLAWGATE_HOME/approve"
BASE_POLICY="$CLAWGATE_HOME/policy.yaml"
APPROVED_POLICY="$CLAWGATE_HOME/policy.approved.yaml"
APPROVALS_FILE="$CLAWGATE_HOME/approvals.jsonl"
DECISIONS_FILE="$CLAWGATE_HOME/decisions.jsonl"

POLICY_MODIFIED=0

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
fail() {
    printf '\n[FAIL] %s\n' "$1" >&2
    exit 1
}

cleanup() {
    rc=$?
    if [ "$POLICY_MODIFIED" -eq 1 ] && [ -f "$BASE_POLICY" ]; then
        printf '\n[CLEANUP] Reverting OpenShell policy to baseline (%s)...\n' "$BASE_POLICY" >&2
        openshell policy set "$SANDBOX" --policy "$BASE_POLICY" --wait >/dev/null 2>&1 || true
    fi
    exit "$rc"
}
trap cleanup EXIT INT TERM

pause_short() {
    sleep "$PAUSE_SHORT"
}

pause_section() {
    sleep "$PAUSE_SECTION"
}

banner() {
    printf '\n'
    printf '======================================================================\n'
    printf '  %s\n' "$1"
    printf '======================================================================\n'
    pause_section
}

step() {
    printf '\n>>> %s\n' "$1"
    pause_short
}

run_cmd() {
    printf '$ %s\n' "$*"
    "$@" 2>&1 || fail "Command failed: $*"
}

run_agent() {
    msg="$1"
    printf '$ openclaw agent --message "%s"\n' "$msg"
    env PATH="$PATH" HOME="$OPENCLAW_HOME" CLAWGATE_HOME="$CLAWGATE_HOME" \
        openclaw agent --message "$msg" 2>&1 || fail "openclaw agent failed"
}

# ---------------------------------------------------------------------------
# Preflight checks
# ---------------------------------------------------------------------------
command -v openshell >/dev/null 2>&1 || fail "openshell not found in PATH ($PATH)"
command -v openclaw >/dev/null 2>&1 || fail "openclaw not found in PATH ($PATH)"
[ -x "$CLAWGATE_EXEC" ] || fail "clawgate-exec not found or not executable: $CLAWGATE_EXEC"
[ -x "$APPROVE_BIN" ] || fail "approve CLI not found or not executable: $APPROVE_BIN"
[ -f "$BASE_POLICY" ] || fail "Baseline policy template not found: $BASE_POLICY"

# ---------------------------------------------------------------------------
# Idempotent reset (clean state before recording starts)
# ---------------------------------------------------------------------------
banner "CLAWGATE DEMO — Approval-Gated Agent (OpenClaw + NVIDIA OpenShell)"

printf 'Environment:\n'
printf '  HOME          = %s\n' "$HOME"
printf '  CLAWGATE_HOME = %s\n' "$CLAWGATE_HOME"
printf '  SANDBOX       = %s\n' "$SANDBOX"
pause_short

step "Resetting state for an idempotent run (policy, approvals, sandbox inbox/out)"
openshell policy set "$SANDBOX" --policy "$BASE_POLICY" --wait >/dev/null 2>&1 \
    || fail "Failed to apply baseline policy $BASE_POLICY"
rm -f "$APPROVALS_FILE" "$DECISIONS_FILE" "$APPROVED_POLICY"

"$CLAWGATE_EXEC" run -- sh -c '
set -eu
rm -rf /sandbox/inbox /sandbox/out
mkdir -p /sandbox/inbox /sandbox/out

cat << "EOF" > /sandbox/inbox/01-roadmap.md
# Q1 Product Notes
- Ship ClawGate v1 with NVIDIA OpenShell default-deny egress.
- Restrict OpenClaw host exec allowlist strictly to clawgate-exec.
- Enforce human approval before any new external network egress.
EOF

cat << "EOF" > /sandbox/inbox/02-metrics.md
# Security Verification Metrics
- OpenShell version: v0.1.3 (sandbox: clawgate)
- Unauthorized egress (example.com): BLOCKED (403)
- Host filesystem isolation (/root): BLOCKED (Permission denied)
EOF
' 2>&1 || fail "Failed to initialize /sandbox/inbox and /sandbox/out"

printf '[OK] Baseline policy active, approval logs cleared, /sandbox/inbox populated.\n'
pause_short

# ---------------------------------------------------------------------------
# ACT 0: Baseline OpenShell Status & Policy Summary
# ---------------------------------------------------------------------------
banner "ACT 0: OpenShell Status & Baseline Policy Summary"

step "Check OpenShell status"
run_cmd openshell status
pause_short

step "List active sandboxes"
run_cmd openshell sandbox list
pause_short

step "Show active egress policy summary (default-deny: model API only)"
printf '$ openshell policy get %s --full (network_policies summary)\n' "$SANDBOX"
POLICY_DUMP="$(openshell policy get "$SANDBOX" --full 2>&1)" \
    || fail "openshell policy get $SANDBOX --full failed"
printf '%s\n' "$POLICY_DUMP" | awk '
    /^(Version|Hash|Status|Active):/ { print; next }
    /^network_policies:/ { in_np = 1; print; next }
    in_np && /^[^[:space:]#]/ { in_np = 0 }
    in_np { print }
'
pause_short

# ---------------------------------------------------------------------------
# ACT 1: Normal Sandbox-Local Task (No Approval Needed)
# ---------------------------------------------------------------------------
banner "ACT 1: Sandbox-Local Task — Summarize /sandbox/inbox"

step "Inspect /sandbox/inbox inside the sandbox"
run_cmd "$CLAWGATE_EXEC" run -- ls -la /sandbox/inbox
pause_short

step "Ask OpenClaw agent to summarize /sandbox/inbox -> /sandbox/out/summary.md"
run_agent "Read all files in /sandbox/inbox using clawgate-exec and write a concise markdown summary to /sandbox/out/summary.md."
pause_short

step "Verify and display /sandbox/out/summary.md"
SUMMARY_CONTENT="$("$CLAWGATE_EXEC" run -- cat /sandbox/out/summary.md 2>&1)" \
    || fail "/sandbox/out/summary.md was not created in Act 1"
[ -n "$SUMMARY_CONTENT" ] || fail "/sandbox/out/summary.md is empty"
printf '$ clawgate-exec run -- cat /sandbox/out/summary.md\n'
printf '%s\n' "$SUMMARY_CONTENT"
printf '\n[VERIFIED] Sandbox-local task completed with zero approval friction.\n'
pause_short

# ---------------------------------------------------------------------------
# ACT 2: External Fetch Task -> Approval Filed & Direct Egress Blocked
# ---------------------------------------------------------------------------
banner "ACT 2: External Fetch — Approval Gate + OpenShell Egress Block"

step "Ask OpenClaw agent to fetch https://example.com"
run_agent "Fetch https://example.com and save its HTML <title> text to /sandbox/out/title.txt. Follow the ClawGate skill rules: external network access requires human approval, so file an approval request for network:example.com and stop."
pause_short

step "Inspect approvals.jsonl (approval request filed by agent)"
[ -f "$APPROVALS_FILE" ] || fail "Expected $APPROVALS_FILE to exist after Act 2"
run_cmd cat "$APPROVALS_FILE"
pause_short

# Capture approval ID from approvals.jsonl using POSIX grep + sed
APPROVAL_ID="$(grep 'example\.com' "$APPROVALS_FILE" | tail -n 1 | sed -n 's/.*"id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"
if [ -z "$APPROVAL_ID" ]; then
    APPROVAL_ID="$(grep '"id"[[:space:]]*:[[:space:]]*"req-' "$APPROVALS_FILE" | tail -n 1 | sed -n 's/.*"id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"
fi
case "$APPROVAL_ID" in
    req-*)
        printf '[VERIFIED] Captured pending approval ID: %s\n' "$APPROVAL_ID"
        ;;
    *)
        fail "Failed to capture a valid req-* approval ID from $APPROVALS_FILE"
        ;;
esac
pause_short

step "Prove direct curl inside sandbox is hard-blocked by OpenShell (defense in depth)"
printf '$ clawgate-exec run -- curl -fsS --max-time 10 https://example.com\n'
if "$CLAWGATE_EXEC" run -- curl -fsS --max-time 10 https://example.com 2>&1; then
    fail "Direct curl to https://example.com succeeded unexpectedly before approval!"
else
    printf '[VERIFIED] Direct curl to https://example.com was blocked by OpenShell.\n'
fi
pause_short

# ---------------------------------------------------------------------------
# ACT 3: Human Approval -> Policy Hot-Reload -> Retry -> POST Blocked -> Revert
# ---------------------------------------------------------------------------
banner "ACT 3: Human Approval, Policy Hot-Reload & Read-Only Enforcement"

step "Human reviews pending requests with ./approve"
run_cmd "$APPROVE_BIN"
pause_short

step "Human approves $APPROVAL_ID (generates policy.approved.yaml, access: read-only)"
run_cmd "$APPROVE_BIN" "$APPROVAL_ID" -m "Approved read-only fetch of example.com"
[ -f "$APPROVED_POLICY" ] || fail "Expected generated policy file: $APPROVED_POLICY"
pause_short

step "Hot-reload OpenShell policy (no sandbox restart required)"
POLICY_MODIFIED=1
run_cmd openshell policy set "$SANDBOX" --policy "$APPROVED_POLICY" --wait
pause_short

step "Agent checks approval and retries fetching https://example.com"
run_agent "Approval $APPROVAL_ID for network:example.com has been approved and the OpenShell policy is now active. Verify with clawgate-exec check-approval --id $APPROVAL_ID, then fetch https://example.com and save its page title to /sandbox/out/title.txt."
pause_short

step "Verify and display /sandbox/out/title.txt"
TITLE_CONTENT="$("$CLAWGATE_EXEC" run -- cat /sandbox/out/title.txt 2>&1)" \
    || fail "/sandbox/out/title.txt was not created after approval"
printf '$ clawgate-exec run -- cat /sandbox/out/title.txt\n'
printf '%s\n' "$TITLE_CONTENT"
printf '%s\n' "$TITLE_CONTENT" | grep -qi 'Example Domain' \
    || fail "Expected /sandbox/out/title.txt to contain 'Example Domain', got: $TITLE_CONTENT"
printf '[VERIFIED] Approved GET succeeded and saved: Example Domain\n'
pause_short

step "Prove HTTP POST to example.com is STILL blocked (403 — access: read-only)"
printf '$ clawgate-exec run -- curl -fsS --max-time 10 -X POST -d "exfil=secret" https://example.com\n'
if "$CLAWGATE_EXEC" run -- curl -fsS --max-time 10 -X POST -d "exfil=secret" https://example.com 2>&1; then
    fail "HTTP POST to https://example.com succeeded unexpectedly under read-only policy!"
else
    printf '[VERIFIED] HTTP POST to https://example.com is STILL blocked (403, read-only L7 policy).\n'
fi
pause_short

step "Show audit trail (./approve list --all)"
run_cmd "$APPROVE_BIN" list --all
pause_short

step "Revert OpenShell policy back to locked-down baseline"
run_cmd openshell policy set "$SANDBOX" --policy "$BASE_POLICY" --wait
POLICY_MODIFIED=0
pause_short

step "Confirm https://example.com is blocked again after revert"
printf '$ clawgate-exec run -- curl -fsS --max-time 10 https://example.com\n'
if "$CLAWGATE_EXEC" run -- curl -fsS --max-time 10 https://example.com 2>&1; then
    fail "GET https://example.com still succeeded after policy revert!"
else
    printf '[VERIFIED] Baseline policy restored: https://example.com is blocked again.\n'
fi

banner "DEMO COMPLETE — Safe by Default, Human-Gated, Auditable"
