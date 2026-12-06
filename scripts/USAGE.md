# HexMind agent — usage (post-migration)

20 tools. all autoagents (orchestrator, dag, file_surfer) run on the new
tool-calling loop. no regex ReAct in the normal path.

## list all tools

**in the REPL:**
```
hexmind> tools
```
shows name / tags / danger-flag / description, sorted so dangerous tools float up.

**from the shell:**
```bash
python -m scripts.demo_agent list
```

## call a tool manually

```bash
python -m scripts.demo_agent call payload_encode '{"data":"<script>alert(1)</script>"}'
python -m scripts.demo_agent call port_scan     '{"host":"scanme.nmap.org","ports":"22,80,443"}'
python -m scripts.demo_agent call jwt_analyze   '{"token":"eyJhbGciOiJub25lIn0.eyJ1IjoiYSJ9."}'
python -m scripts.demo_agent call secret_scan   '{"path":"./"}'
```

returns a structured dict. no LLM involved — pure python.

## how the agent uses tools in a normal chat

in Agent/Hacker mode, you just talk:

```
hexmind> find open ports on scanme.nmap.org and tell me what's exploitable
```

what happens under the hood:

1. `core/chat.py` routes to `brain/autoagent/agent_loop.run_agent`.
2. loop picks the provider path:
   - openrouter / openai / deepseek → OpenAI native `tool_calls`
   - anthropic → `tool_use` blocks
   - gemini → `function_declarations`
   - ollama / offline → JSON-line ReAct fallback (`{"tool":"...","args":{...}}`)
3. model emits `port_scan(host="scanme.nmap.org")` → registry dispatches → sandbox runs → structured result goes back as `tool`/`tool_result`/`function_response`.
4. model emits `http_probe(url="...")` → repeat. up to 8 iterations.
5. model emits plain text → returned to you.

every shell escape goes through `shell_run`, which routes to `brain/autoagent/sandbox.py`:
- cwd pinned to `~/.hexmind/workspaces/<session>/`
- 11 danger-pattern regexes (`rm -rf /`, `dd of=/dev/`, fork bomb, `curl | sh`, `chmod -R 777 /`, `iptables -F`, …) prompt y/N
- `HEXMIND_UNSAFE=1` skips the prompt
- every exec logged to `~/.hexmind/logs/hexmind.log` (rotating, 2MB × 3)

## dangerous tools

| tool | gating |
|---|---|
| `shell_run` | sandbox danger-regex + interactive confirm (or `HEXMIND_UNSAFE=1`) |
| `http_bruteforce` | refuses unless called with `confirm_authorized: true` |

everything else is read-only or OOB-safe.

## swarm

tokens:
- `~/.hexmind/swarm_token` auto-generated (48 hex chars, 0600). default `"hexmind_swarm_secret"` is now refused.
- CORS off by default (set `HEXMIND_SWARM_CORS=...` to enable).
- worker only executes `cmd_template.{TARGET}` substitutions whose head binary is in `HEXMIND_SWARM_ALLOW` (default: `curl,wget,nmap,httpx,nslookup,dig,whois,ping,host`).

## adding your own tool

```python
# brain/autoagent/tools_myext.py
from .tool_base import Tool, register

def my_tool(host: str, port: int = 80) -> dict:
    return {"ok": True, "host": host, "port": port}

register(Tool(
    name="my_tool",
    description="one-line what it does",
    parameters={
        "type": "object",
        "properties": {
            "host": {"type": "string"},
            "port": {"type": "integer", "default": 80},
        },
        "required": ["host"],
    },
    run=my_tool,
    dangerous=False,       # True → floats to top of `tools` + gating responsibility on you
    tags=["recon"],
))
```

then in `brain/autoagent/tools_builtin.py` add `from . import tools_myext`.
auto-picked up by every provider path on next agent run.
