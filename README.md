<div align="center">
  <img src="HexMindLogo.png" alt="HexMind Logo" width="220" style="filter: drop-shadow(0 0 15px rgba(0,255,136,0.5));"/>

  # 💠 HexMind v3.0 — XD-Upgrade

  **Autonomous AI pentesting agent with a real tool-calling loop, 27 structured tools, and session-aware chaining.**

  [![Tool loop](https://img.shields.io/badge/Agent-Native_Tool_Calling-00ff88?style=for-the-badge)](https://)
  [![Tools](https://img.shields.io/badge/Registry-27_tools_/_17_scanners-ff79c6?style=for-the-badge)](https://)
  [![Sandbox](https://img.shields.io/badge/Shell-Sandboxed-blue?style=for-the-badge)](https://)

  <br>

  <p align="center">
    <b>HexMind</b> talks to Claude / GPT / Gemini / Ollama via their native function-calling APIs,
    runs a ratcheting recon → probe → exploit chain, dedupes repeat calls, defaults args from a
    session target, and emits severity-tagged findings you can roll up into a report.
  </p>
</div>

---

## What changed in XD-Upgrade

The old v2.5 was mostly LLM-prompt wrappers around a fragile regex ReAct loop. This branch rips that
out and replaces it with a real tool-calling system. Everything below is actual working code — not
marketing.

### Core
- **New agent loop** — native function-calling on OpenAI / OpenRouter / DeepSeek / Anthropic / Gemini,
  with a JSON ReAct text fallback for Ollama / offline. Replaces the legacy regex `Thought:/Action:` scraper.
- **Tool registry** — every capability is a `Tool(name, description, JSON schema, run, dangerous, produces_findings)`.
  Auto-exported to every provider's schema format.
- **Sandboxed shell** — every command goes through `brain/autoagent/sandbox.py`: cwd pinned to
  `~/.hexmind/workspaces/<session>/`, 11-pattern danger regex refuses `rm -rf /`, `curl | sh`,
  `dd of=/dev/*`, fork bombs, etc. Set `HEXMIND_UNSAFE=1` to bypass.
- **Structured logging** — rotating file at `~/.hexmind/logs/hexmind.log`.
- **Swarm hardening** — auto-generated 48-hex token at `~/.hexmind/swarm_token`
  (0600); refuses the old `hexmind_swarm_secret` default; CORS off by default; worker head-binary
  allowlist via `HEXMIND_SWARM_ALLOW`.

### Chaining intelligence
- **Follow-up rules** (`brain/autoagent/followup.py`) — every tool result is enriched with a
  `next_steps` array. `param_discover` finding `?url=hello` echoed → suggests `xss_test`, `sqli_test`,
  `open_redirect_test`, `ssrf_probe` on that exact param. `http_probe` fingerprinting WordPress →
  suggests `dir_discover` with `wp-admin/xmlrpc.php/wp-json`. The model sees these in the same JSON
  it just read and chains naturally.
- **Call dedup** — SHA-1 of `(tool, canonical-args)`. A second identical call is short-circuited to
  a nudge telling the model which tools it already ran.
- **Session context** — `set_target()` pins a host; subsequent tool calls can omit `url/host/domain`
  and the dispatcher injects them from `session.base_url` / `session.target`.
- **Planner preamble** — explicit chain-of-tools guidance baked into every system prompt.

### Findings & reporting
- **One schema** across every scanner tool: `{severity, title, evidence, target, cwe, fix, details}`.
- **`report_gen`** tool — markdown / terminal / json output, grouped by severity then target,
  with CWE tags, evidence, and remediation. Rolls up straight from the session's recorded findings.

### Registry (27 tools)

```
SCANNER + DANGEROUS
  file_upload_test         — 9 upload probes (php/.phtml/.jsp/.svg/null-byte/double-ext)
  http_bruteforce          — rate-limited login brute-forcer (confirm_authorized required)
  shell_run                — sandboxed shell (danger-regex gated)

SCANNER
  port_scan                — threaded connect-scan + banner grab
  subdomain_enum           — crt.sh + optional subfinder
  http_probe               — status/title + 13 tech fingerprints
  dir_discover             — threaded content discovery
  param_discover           — reflected-param discovery (60-word default list)
  xss_test                 — context-aware (html/attr/script/href)
  sqli_test                — error (7 DBs) + boolean + time + UNION col-count
  lfi_test                 — + PHP wrappers (filter/data/expect/zip)
  open_redirect_test       — Location-header leak detector
  ssrf_probe               — AWS/GCP/Azure/DO/Oracle/Alibaba meta + file:// + gopher://
  cors_check               — Origin reflection, null-origin, wildcard+credentials
  host_header_test         — Host / X-Forwarded-Host injection
  cookie_audit             — Secure/HttpOnly/SameSite, session-cookie aware
  jwt_analyze              — alg=none, HMAC crack, exp, kid/jku sinks
  linux_privesc_scan       — 13 enum cmds + 13-entry GTFOBins hint set
  secret_scan              — 18 rules (AWS/GCP/Google/Slack/GH-PAT/Stripe/Mongo/Postgres/PEM/JWT…)

UTILITY
  payload_encode           — real URL/b64/hex/html/unicode/mysql-ws/case-rand/utf7
  hash_identify            — 17 regex sigs + hashcat mode table
  hash_crack               — hashcat/john wrapper
  revshell_gen             — 10 languages + 3 listener styles
  persistence_gen          — cron/bashrc/systemd/ssh_key/windows_reg/windows_task snippets

SESSION / REPORT
  set_target               — pin session target
  session_summary          — rolling discovery state
  report_gen               — markdown/terminal/json severity+target report
```

---

## Quick start

### Install
```bash
git clone -b XD-Upgrade https://github.com/zidhuxdev/hexmind.git
cd hexmind
pip install -r requirements.txt
python hexmind.py
```

### Pick a provider — HexMind auto-detects from env
```bash
export OPENROUTER_API_KEY=...       # or OPENAI_API_KEY / ANTHROPIC_API_KEY
# offline: `brain` command inside the REPL pulls Ollama + a model
```

### Inside the REPL

```
hexmind> tools                       # see the registry + SCANNER / DANGEROUS badges + session state
hexmind> agent                       # toggle Agent Mode
hexmind> scan example.com for web vulns     # the agent chains the tools itself
hexmind> report                      # render the session's findings
hexmind> !nmap -sV example.com       # shell commands via sandbox
hexmind> builtins                    # legacy mini-tools menu
```

### Drive tools directly

```bash
# list
python -m scripts.demo_agent list

# call one
python -m scripts.demo_agent call port_scan     '{"host":"scanme.nmap.org","ports":"22,80,443"}'
python -m scripts.demo_agent call param_discover '{"url":"http://httpbin.org/get"}'
python -m scripts.demo_agent call jwt_analyze   '{"token":"eyJhbGciOiJub25lIn0.eyJ1IjoiYSJ9."}'

# full chain (deterministic — no LLM required)
python -m scripts.test_chain

# agent-driven (needs an API key in env)
python -m scripts.test_chain --agent --url http://httpbin.org/get
```

---

## How the agent reasons

```
user> "scan https://example.com for web vulns"

↓ set_target(target="https://example.com")                    # one-shot pin
↓ http_probe()                                                # url injected from session
      → {technologies: ["WordPress", "PHP"], ...}
      → next_steps: [dir_discover(wp paths), lfi_test(?file=), cookie_audit, param_discover]
↓ param_discover()                                            # url injected
      → findings: [reflected: q, id, file, url]
      → next_steps: [xss_test(q), sqli_test(q), lfi_test(file), ssrf_probe(url) ...]
↓ xss_test(param="q")
      → finding(high): "reflected XSS — payload lands raw in html context"
↓ lfi_test(param="file")
      → finding(critical): "LFI — linux /etc/passwd via dotdot"
↓ report_gen(fmt="markdown")
      → grouped markdown report, ready to share
```

Everything shell-level goes through the sandbox. Dangerous tools (`shell_run`,
`http_bruteforce`, `file_upload_test`) are flagged — confirm interactively or via
explicit boolean args.

---

## Safety

| gate | where |
|---|---|
| sandboxed cwd per session | `brain/autoagent/sandbox.py` |
| danger-pattern regex (rm /, dd of=/dev/, fork bomb, curl \| sh, chmod -R 777, iptables -F, …) | same |
| `shell_run` tool is the **only** way agent runs commands | `brain/autoagent/tools_util.py` |
| `http_bruteforce` requires `confirm_authorized=true` | `brain/autoagent/tools_auth.py` |
| swarm token auto-generated, weak defaults refused | `brain/autoagent/swarm.py` |
| swarm worker head-binary allowlist | `HEXMIND_SWARM_ALLOW` env |
| web `/api/terminal` refuses danger patterns unconditionally | `modules/web_server.py` |
| structured logging of every exec | `~/.hexmind/logs/hexmind.log` |

Authorized testing only. The authors are not responsible for misuse.

---

## Repo layout

```
core/
  app.py              REPL + commands (`tools`, `!cmd`, `agent`, `dashboard`, …)
  chat.py             ChatEngine — delegates agent loop to brain/autoagent
  web_portal.py       Flask + Socket.IO dashboard
brain/
  autoagent/
    tool_base.py      Tool dataclass + ToolRegistry
    agent_loop.py     Native tool-calling (OpenAI / Anthropic / Gemini / ReAct fallback)
    sandbox.py        The one allowed shell path
    findings.py       Severity + Finding + tool_result envelope
    followup.py       Rule-based next_steps enrichment
    session.py        Target + rolling discovery state
    report.py         Terminal / markdown / JSON reporting
    tools_recon.py    port_scan / subdomain_enum / http_probe / dir_discover
    tools_web.py      xss/sqli/lfi/ssrf/redirect/cors/host-header/param/upload
    tools_auth.py     jwt / cookies / http_bruteforce
    tools_postex.py   revshell / privesc / persistence
    tools_util.py     payload_encode / hash_identify / hash_crack / secret_scan / shell_run
    tools_session.py  set_target / session_summary / report_gen
    tools_builtin.py  side-effect import to populate REGISTRY
  offline.py          Offline NL→shell + 3-tier brain
  local_llm.py        Ollama-first local LLM manager
scripts/
  demo_agent.py       list / call single tool
  test_chain.py       deterministic or agent-driven full chain
  USAGE.md            agent usage guide
modules/
  bounty_hunter.py    24/7 recon daemon (sandboxed)
  web_server.py       Flask dashboard (sandboxed /api/terminal)
  …                   (chains, autopwn, ghost_mode, zero_day_monitor, etc.)
```

---

## Adding a tool

```python
# brain/autoagent/tools_myext.py
from .tool_base import Tool, register
from .findings import finding, tool_result

def my_scan(target: str) -> dict:
    findings = [finding("medium", "something", evidence="...", target=target)]
    return tool_result("my_scan", target, findings)

register(Tool(
    name="my_scan",
    description="one-line what it does",
    parameters={"type":"object","properties":{"target":{"type":"string"}},"required":["target"]},
    run=my_scan,
    tags=["recon"],
))
```

Then add `from . import tools_myext` to [tools_builtin.py](brain/autoagent/tools_builtin.py).
Auto-picked up by every provider path on next agent run.

---

<div align="center">
  <img src="https://capsule-render.vercel.app/render?type=wave&color=00ff88&height=100&section=footer" width="100%"/>
  <b>Authorized testing only. Build the future.</b>
</div>
