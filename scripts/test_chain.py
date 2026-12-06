"""
End-to-end chain test for the HexMind agent.

Runs a realistic multi-tool recon workflow against safe public targets
(httpbin.org / scanme.nmap.org). Works in two modes:

  deterministic  — pure python, no LLM. Walks the canonical chain and
                   prints every tool call + findings. Default. No API key
                   required. Use this to verify the toolkit end-to-end.

  agent          — drives the real agent_loop. Needs an API key. Set
                   OPENROUTER_API_KEY, OPENAI_API_KEY, or ANTHROPIC_API_KEY
                   in the environment. Prints every iteration, every tool
                   call, and the final summary.

Usage:
  python -m scripts.test_chain                 # deterministic
  python -m scripts.test_chain --agent         # LLM-driven
  python -m scripts.test_chain --target scanme.nmap.org
"""

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from brain.autoagent import tools_builtin  # noqa: F401 — registers tools
from brain.autoagent.tool_base import REGISTRY
from brain.autoagent.findings import render_table

RESET, BOLD, DIM, CYAN, YELLOW, GREEN, RED, MAGENTA = (
    "\x1b[0m", "\x1b[1m", "\x1b[2m", "\x1b[36m", "\x1b[33m", "\x1b[32m", "\x1b[31m", "\x1b[35m"
)


def _hr(label=""):
    line = "─" * 72
    print(f"\n{CYAN}{line}{RESET}")
    if label:
        print(f"{BOLD}{label}{RESET}")
        print(f"{CYAN}{line}{RESET}")


def _call(tool_name: str, args: dict) -> dict:
    from brain.autoagent.followup import enrich
    t0 = time.perf_counter()
    tool = REGISTRY.get(tool_name)
    if not tool:
        print(f"{RED}  ✖ unknown tool: {tool_name}{RESET}")
        return {"ok": False, "error": "unknown tool"}
    danger = f" {RED}[DANGEROUS]{RESET}" if tool.dangerous else ""
    kind = f" {MAGENTA}[SCANNER]{RESET}" if tool.produces_findings else ""
    print(f"\n{YELLOW}⚙  {tool_name}{RESET}{kind}{danger}  {DIM}args={json.dumps(args, default=str)[:140]}{RESET}")
    result = tool.call(args)
    if isinstance(result, dict):
        result = enrich(tool_name, result)
    dt = int((time.perf_counter() - t0) * 1000)
    ok = result.get("ok", False)
    tag = f"{GREEN}OK{RESET}" if ok else f"{RED}FAIL{RESET}"
    sev = result.get("max_severity")
    sev_tag = f" {MAGENTA}max_severity={sev}{RESET}" if sev else ""
    print(f"  [{tag}] {dt}ms{sev_tag}")
    if "findings" in result:
        print(render_table(result["findings"]))
    elif not ok and result.get("error"):
        print(f"  {RED}error: {result['error']}{RESET}")
    nxt = result.get("next_steps") or []
    if nxt:
        print(f"  {CYAN}↳ next_steps:{RESET}")
        for s in nxt[:6]:
            print(f"    • {s.get('tool','?')}({json.dumps(s.get('args', {}), default=str)[:60]}) — {s.get('why','')}")
    return result


def deterministic_chain(target_host: str, probe_url: str):
    """Canonical workflow: enumerate -> probe -> fuzz -> vuln checks."""
    # Pin session so later tools can omit host/url, and the report rolls up.
    from brain.autoagent.session import reset as reset_session
    reset_session()
    _call("set_target", {"target": probe_url})
    _hr("1) RECON — port scan + http probe + subdomain enum")
    _call("port_scan", {"host": target_host, "ports": "22,80,443,8080,8443",
                        "timeout": 1.5, "workers": 50})
    _call("subdomain_enum", {"domain": "example.com", "use_subfinder": False})
    _call("http_probe", {"url": probe_url, "timeout": 15})

    _hr("2) CONTENT + COOKIES — dir discover + cookie audit")
    _call("dir_discover", {"url": probe_url, "timeout": 5, "workers": 15,
                           "wordlist": ["robots.txt", "sitemap.xml", "status",
                                        "headers", "get", ".env", "admin"]})
    _call("cookie_audit", {"url": "http://httpbin.org/cookies/set?sid=abc123&token=xyz"})

    _hr("3) PARAMETERS + WEB VULNS — param discover + xss / sqli / lfi / ssrf / redirect")
    _call("param_discover", {"url": probe_url + "?q=hello",
                             "wordlist": ["q", "search", "page", "id", "file", "url", "redirect"],
                             "timeout": 6, "workers": 10})
    _call("xss_test", {"url": "http://httpbin.org/anything?q=test", "param": "q"})
    _call("sqli_test", {"url": "http://httpbin.org/anything?id=1", "param": "id",
                        "time_threshold_ms": 10_000})  # never fires on httpbin
    _call("lfi_test", {"url": "http://httpbin.org/anything?file=home", "param": "file"})
    _call("ssrf_probe", {"url": "http://httpbin.org/anything?url=http://x", "param": "url"})
    _call("open_redirect_test", {"url": "http://httpbin.org/redirect-to?url=http://x", "param": "url"})

    _hr("4) MISCONFIG — CORS + host header")
    _call("cors_check", {"url": "http://httpbin.org/response-headers?"
                                "Access-Control-Allow-Origin=*&Access-Control-Allow-Credentials=true"})
    _call("host_header_test", {"url": probe_url, "attacker_host": "evil.hexmind.test"})

    _hr("5) UTILITY — payload encode / hash id / jwt / secret scan")
    _call("payload_encode", {"data": "' OR 1=1--",
                             "encodings": ["url", "url_double", "hex", "b64", "mysql_comment"]})
    _call("hash_identify", {"value": "5f4dcc3b5aa765d61d8327deb882cf99"})
    _call("jwt_analyze", {"token": "eyJhbGciOiJub25lIiwidHlwIjoiSldUIn0."
                                   "eyJ1c2VyIjoiYWRtaW4ifQ."})
    import tempfile
    import pathlib
    tmp = pathlib.Path(tempfile.mkstemp(suffix=".env")[1])
    tmp.write_text(
        "AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE\n"
        "github_token=ghp_abcdefghijklmnopqrstuvwxyz0123456789\n"
        "db=postgres://u:p@localhost/x\n"
    )
    _call("secret_scan", {"path": str(tmp)})
    tmp.unlink(missing_ok=True)

    _hr("6) REPORT")
    rep = _call("report_gen", {"fmt": "terminal"})
    if rep.get("report"):
        print()
        print(rep["report"])


def agent_chain(target_host: str, probe_url: str):
    """Hand the goal to the real agent_loop. Requires an API key."""
    # Fake the minimum ChatEngine surface the loop uses.
    class _FakeEngine:
        def __init__(self):
            self.mode = "Agent Mode"
            self.history = []
            self.emit_callback = lambda m: sys.stdout.write(m)
            self.provider = self._detect_provider()

        def _detect_provider(self):
            if os.environ.get("ANTHROPIC_API_KEY"):
                return {"type": "anthropic", "api_key": os.environ["ANTHROPIC_API_KEY"],
                        "model": os.environ.get("HEXMIND_MODEL", "claude-3-5-sonnet-latest")}
            if os.environ.get("OPENROUTER_API_KEY"):
                return {"type": "openrouter", "api_key": os.environ["OPENROUTER_API_KEY"],
                        "model": os.environ.get("HEXMIND_MODEL", "openai/gpt-4o-mini")}
            if os.environ.get("OPENAI_API_KEY"):
                return {"type": "openai", "api_key": os.environ["OPENAI_API_KEY"],
                        "model": os.environ.get("HEXMIND_MODEL", "gpt-4o-mini"),
                        "base_url": "https://api.openai.com/v1"}
            return {"type": "ollama", "model": os.environ.get("HEXMIND_MODEL", "llama3.2:3b")}

        def is_offline(self): return False

        def build_system_prompt(self, _msg=""):
            return ("You are a penetration-testing agent. Authorized targets only. "
                    "Chain tools, cite findings by severity, finish with a short summary.")

    goal = (f"Perform a lightweight recon + vulnerability sweep on {probe_url}. "
            f"Use the full chain: probe, enumerate parameters, test the common "
            f"web-class issues (xss, sqli, lfi, ssrf, cors, host header), "
            f"audit cookies. Summarise findings by severity at the end.")
    from brain.autoagent.agent_loop import run_agent
    engine = _FakeEngine()
    _hr(f"AGENT RUN — provider={engine.provider['type']} model={engine.provider.get('model')}")
    print(f"{DIM}goal: {goal}{RESET}\n")
    out = run_agent(engine, goal, REGISTRY, max_iterations=12)
    _hr("AGENT SUMMARY")
    print(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", default="scanme.nmap.org",
                    help="host for port_scan (safe default: scanme.nmap.org)")
    ap.add_argument("--url", default="http://httpbin.org/get",
                    help="probe URL for web tools (safe default: httpbin.org/get)")
    ap.add_argument("--agent", action="store_true",
                    help="drive the real agent_loop (needs API key)")
    args = ap.parse_args()

    print(f"{BOLD}HexMind end-to-end chain{RESET}")
    print(f"{DIM}target={args.target}  probe_url={args.url}{RESET}")
    print(f"{DIM}tools in registry: {len(REGISTRY.all())}{RESET}")

    if args.agent:
        agent_chain(args.target, args.url)
    else:
        deterministic_chain(args.target, args.url)

    print(f"\n{GREEN}done.{RESET}")


if __name__ == "__main__":
    main()
