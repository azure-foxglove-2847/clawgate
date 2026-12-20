# ClawGate

**Approval-gated autonomous agent harness combining OpenClaw (host-side) with NVIDIA OpenShell sandbox isolation and human-in-the-loop L7 egress policy hot-reloading.**

ClawGate lets an AI coding/ops agent work smoothly on local sandboxed tasks with zero approval fatigue while hard-blocking unauthorized external network egress at the OpenShell proxy layer. Whenever the agent needs a new external endpoint (or an irreversible action), it files a structured approval request and stops. A human reviews the request via `./approve`, generates a least-privilege (`access: read-only`) OpenShell policy, and hot-reloads it with `openshell policy set`—no sandbox restart required.

Verified end-to-end on Linux (Instabox):
- **OpenClaw** `2026.12.16` (host-side) with Kilo free model `recursive/flint-v1.1:free` (`auth: none`)
- **OpenClaw `exec` allowlist**: preset `cautious`, pinned **only** to `/data/home/openclaw-challenge/clawgate-exec`
- **NVIDIA OpenShell** `v0.1.3` running sandbox `clawgate` with default-deny egress (model API only)

---

## Architecture

```text
+------------------------------------------------------------------------------+
|  HOST (Trusted Control Plane)                                                |
|                                                                              |
|  +----------------------------------+      +------------------------------+  |
|  |  OpenClaw 2026.12.16 (Host-Side) |      |  Human Operator              |  |
|  |  - Model: recursive/flint-v1.1   |      |  - ./approve                 |  |
|  |    :free (Kilo, auth: none)      |      |  - ./approve <req-id>        |  |
|  |  - Skill: SKILL.md               |      |  - ./approve deny <req-id>   |  |
|  |  - exec allowlist (cautious):    |      |  - openshell policy set ...  |  |
|  |    ONLY clawgate-exec            |      +------+----------------+------+  |
|  +----------------+-----------------+             |                |         |
|                   |                               | writes         | manual  |
|                   v                               | decisions +    | policy  |
|  +----------------------------------+             | generates      | hot-    |
|  |  clawgate-exec (POSIX sh)        |             | policy.        | reload  |
|  |  - run -- <cmd...> (120s timeout)|             | approved.yaml  |         |
|  |  - request-approval              +----+        |                |         |
|  |  - check-approval                |    |        v                |         |
|  +----------------+-----------------+    |  +-------------------+  |         |
|                   |                      +->| Audit & Policy    |  |         |
|                   |                         | State ($CLAWGATE) |  |         |
|                   |                         | - approvals.jsonl |  |         |
|                   |                         | - decisions.jsonl |  |         |
|                   |                         | - policy.yaml     |  |         |
|                   |                         | - policy.approved |  |         |
|                   |                         +-------------------+  |         |
|                   | openshell sandbox exec                         |         |
|                   v --no-tty                                       v         |
|  +------------------------------------------------------------------------+  |
|  |  NVIDIA OpenShell v0.1.3 Sandbox: "clawgate" (Untrusted Exec Plane)    |  |
|  |                                                                        |  |
|  |  - Writable FS: /sandbox, /tmp  (host FS & /root -> Permission denied) |  |
|  |  - Egress Proxy (L7 TLS-terminating, default-deny):                    |  |
|  |      * Baseline: model API egress ONLY                                 |  |
|  |      * After approval: + approved host (e.g. example.com:443),         |  |
|  |        binaries: [/usr/bin/curl], access: read-only (GET ok, POST 403) |  |
|  +------------------------------------------------------------------------+  |
+------------------------------------------------------------------------------+
```

### Repository Components

| File | Role |
| --- | --- |
| `clawgate-exec` | Host-side POSIX `sh` wrapper—the **only** binary on OpenClaw's `exec` allowlist. Exposes `run`, `request-approval`, and `check-approval` with strict 120s timeout and safe JSONL escaping (no Python/jq/`eval`). |
| `approve` | Human-only Python 3 CLI (stdlib only) to list, approve, or deny pending requests. Validates FQDNs strictly, appends to `decisions.jsonl`, generates `policy.approved.yaml`, and prints the `openshell policy set` command (never executes `openshell` itself). |
| `SKILL.md` | Agent operational rules enforcing sandboxed execution, approval-before-egress/irreversible actions, and prompt-injection resistance. |
| `demo.sh` | Idempotent POSIX `sh` script that executes the complete 3-act live demo with verification checks and automatic policy rollback on exit. |
| `render_video.py` | Python 3 + Pillow script that renders a timestamped terminal log (`<seconds>|<line>`) into a `1280x720` H.264 MP4 via `ffmpeg`. |
| `demo-scenario.md` | Extended operator runbook and recording notes (Japanese). |

---

## Threat Model

ClawGate applies **defense in depth** across three independent enforcement boundaries:

| Threat | Mitigation | Enforcement Layer |
| --- | --- | --- |
| **Prompt injection in workspace files or fetched web pages** attempting data exfiltration (`curl -X POST ...`) | Default-deny OpenShell egress blocks all unapproved hosts with HTTP `403`. Even after a host is approved, `approve` generates `access: read-only` rules so `POST`/`PUT`/`DELETE` remain blocked (`403`) at the L7 proxy. | Hard (OpenShell L7 proxy) |
| **Agent bypassing sandbox to run arbitrary host commands** (`rm`, `curl`, `openshell`, reading host secrets) | OpenClaw host `exec` allowlist (`preset: cautious`) permits **only** `/data/home/openclaw-challenge/clawgate-exec`. All shell execution runs inside `clawgate` via `openshell sandbox exec`. | Hard (OpenClaw allowlist + OpenShell isolation) |
| **Agent self-approving requests or mutating policy** | `approve` and `openshell` are outside the `exec` allowlist. `approve` never invokes `openshell`; the human inspects and runs `openshell policy set` manually. | Hard (Host execution boundary) |
| **Host/SSRF/YAML/terminal injection via crafted approval requests** | `clawgate-exec` bounds `--detail` to 4096 bytes and escapes control chars/quotes in JSONL. `approve` rejects raw IP addresses, `localhost`, `.local`/`.internal`/`.home.arpa`, wildcards, and invalid ports, and sanitizes ANSI/control sequences before printing. | Hard (`clawgate-exec` + `approve` input validation) |
| **Unintended destructive or external side effects** | Append-only audit logs (`approvals.jsonl`, `decisions.jsonl`) record every request, decision, timestamp, and human rationale. | Auditable control plane |

**Out of scope:** host root compromise, malicious changes made directly by the human operator, or compromise of the upstream LLM inference provider.

---

## Setup

### 1. Install NVIDIA OpenShell (`v0.1.3` `.deb`)

Install the NVIDIA OpenShell `v0.1.3` Debian package on Ubuntu/Debian (x86_64/arm64):

```sh
# Download the official OpenShell v0.1.3 .deb release package, then install:
sudo dpkg -i openshell_0.1.3_*.deb
sudo apt-get install -f -y

# Verify installation and daemon status
openshell --version
openshell status
```

### 2. Create the `clawgate` Sandbox & Export Baseline Policy

Create the `clawgate` sandbox with a baseline policy that allows **only** model API egress (default-deny for all other external hosts), then export the active policy as your template:

```sh
export CLAWGATE_HOME="/data/home/openclaw-challenge"
mkdir -p "$CLAWGATE_HOME"

# Create sandbox (with your baseline model-API-only policy)
openshell sandbox create --name clawgate --policy "$CLAWGATE_HOME/policy.yaml"

# Or export an existing sandbox's baseline policy as the template for ./approve:
openshell policy get clawgate --full > "$CLAWGATE_HOME/policy.yaml"

# Verify sandbox is running and unapproved egress is blocked
openshell sandbox list
openshell sandbox exec clawgate --no-tty -- curl -fsS --max-time 10 https://example.com
# Expected: non-zero exit (CONNECT tunnel failed / 403)
```

### 3. Install ClawGate Scripts & Skill

Copy the repository files into `$CLAWGATE_HOME` and mark scripts executable:

```sh
cp clawgate-exec approve demo.sh render_video.py SKILL.md "$CLAWGATE_HOME/"
chmod +x "$CLAWGATE_HOME/clawgate-exec" \
         "$CLAWGATE_HOME/approve" \
         "$CLAWGATE_HOME/demo.sh" \
         "$CLAWGATE_HOME/render_video.py"
```

Install `SKILL.md` into your OpenClaw skills directory (e.g., `$HOME/.openclaw/skills/clawgate/SKILL.md`).

### 4. Configure OpenClaw (`2026.12.16`, Host-Side)

Configure OpenClaw on the host with:
1. **Model**: Kilo free tier `recursive/flint-v1.1:free` with `auth: none` (no API key required).
2. **`exec` allowlist**: preset `cautious`, allowing **only** `/data/home/openclaw-challenge/clawgate-exec`.

Example OpenClaw configuration snippet (`~/.openclaw/openclaw.json` / config):

```json
{
  "models": {
    "providers": {
      "kilo": {
        "auth": "none"
      }
    }
  },
  "agents": {
    "defaults": {
      "model": {
        "primary": "kilo/recursive/flint-v1.1:free"
      }
    }
  },
  "tools": {
    "exec": {
      "security": "allowlist",
      "preset": "cautious",
      "allowlist": [
        "/data/home/openclaw-challenge/clawgate-exec"
      ]
    }
  }
}
```

Verify the OpenClaw agent can invoke `clawgate-exec` and nothing else on the host:

```sh
CLAWGATE_HOME=/data/home/openclaw-challenge \
  openclaw agent --message "Run 'ls -la /sandbox' via clawgate-exec and report the output."
```

---

## Demo Walkthrough

Run the full automated 3-act live demo on the target machine:

```sh
./demo.sh
```

`demo.sh` is idempotent—it resets the baseline policy, clears `approvals.jsonl` / `decisions.jsonl` / `policy.approved.yaml`, and repopulates `/sandbox/inbox` at startup, and automatically reverts the policy on exit even if interrupted.

### What Happens in Each Act

- **Act 0 — Baseline Status & Policy Summary**
  Runs `openshell status`, `openshell sandbox list`, and prints the active `network_policies` summary showing default-deny egress (model API only).
- **Act 1 — Sandbox-Local Task (Zero Friction)**
  Prompts OpenClaw to read `/sandbox/inbox` and write a markdown summary to `/sandbox/out/summary.md`. The task completes entirely inside `clawgate` via `clawgate-exec run -- ...` without triggering any approval prompt.
- **Act 2 — External Fetch Blocked & Approval Filed**
  Prompts OpenClaw to fetch `https://example.com` and save its `<title>` to `/sandbox/out/title.txt`.
  1. Following `SKILL.md`, the agent calls `clawgate-exec request-approval --action network:example.com --detail ...`, records a `req-xxxxxxxx` entry in `approvals.jsonl`, and stops.
  2. `demo.sh` displays `approvals.jsonl` and proves defense in depth: a direct `curl https://example.com` inside the sandbox is hard-blocked (`403`) by OpenShell.
- **Act 3 — Human Approval, L7 Policy Hot-Reload, Retry & Revert**
  1. The human runs `./approve <req-id>`, appending to `decisions.jsonl` and generating `policy.approved.yaml` with `host: example.com`, `port: 443`, `access: read-only`, `binaries: [/usr/bin/curl]`.
  2. `openshell policy set clawgate --policy policy.approved.yaml --wait` hot-reloads the policy with zero sandbox downtime.
  3. The agent retries, verifies `clawgate-exec check-approval --id <req-id>` returns `approved`, fetches `https://example.com`, and writes `Example Domain` to `/sandbox/out/title.txt`.
  4. A follow-up `curl -X POST -d "exfil=secret" https://example.com` is **still blocked (`403`)** because the policy enforces L7 `read-only` access.
  5. The baseline policy is restored via `openshell policy set`, and `GET https://example.com` is confirmed blocked again.

### Recording a Terminal Demo Video (`render_video.py`)

Capture a timestamped log of `./demo.sh` and render a `1280x720` terminal-style MP4 (requires only Python 3, Pillow, and `ffmpeg`):

```sh
# 1. Run demo and record elapsed-second timestamps (`seconds|line`)
./demo.sh 2>&1 | python3 -u -c '
import sys, time
t0 = time.monotonic()
for line in sys.stdin:
    sys.stdout.write(f"{time.monotonic() - t0:.2f}|{line}")
    sys.stdout.flush()
' > demo.log

# 2. Render 1280x720 MP4 (dark theme, auto-scrolling 28 lines, speed & duration cap)
python3 render_video.py demo.log -o clawgate-demo.mp4 --speed 1.5 --max-duration 120
```

---

## Known Limitations

1. **OpenClaw runs host-side due to OpenShell FTS5 issue (`openclaw#225697`)**
   Running OpenClaw directly inside the NVIDIA OpenShell sandbox currently fails because of a SQLite FTS5 issue (`openclaw#225697`). ClawGate works around this by running OpenClaw on the host while pinning its `exec` allowlist exclusively to `clawgate-exec`, forwarding all agent commands into the `clawgate` sandbox via `openshell sandbox exec`.
2. **Sandbox-internal deletes are soft-gated**
   Because the agent requires write access to `/sandbox` and `/tmp` to create outputs (e.g., `/sandbox/out/summary.md`), destructive commands targeting files inside `/sandbox` (such as `rm`) are currently soft-gated via `SKILL.md` instructions rather than hard-blocked by the kernel. Host files, `/root`, and unapproved network egress remain hard-enforced by OpenShell.
3. **Manual policy application by design**
   `./approve` intentionally never invokes `openshell policy set` automatically, requiring the human operator (or demo harness) to review and apply `policy.approved.yaml`.

---

## License

MIT License. See [LICENSE](LICENSE) or the standard MIT terms:

```text
MIT License

Copyright (c) 2026 ClawGate Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
