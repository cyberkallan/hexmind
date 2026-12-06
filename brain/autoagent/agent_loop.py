"""
HexMind agent loop v2 — native tool-calling with a ReAct text fallback.

Routes by provider type:
  openrouter / openai / deepseek  -> OpenAI function-calling
  anthropic                        -> Anthropic tool_use
  gemini                           -> Gemini function-calling
  ollama / local / unknown         -> ReAct text fallback (JSON-line)

Chaining layer:
  * A light plan preamble is appended to the system prompt that lists the
    tools and nudges the model toward the standard recon -> probe -> test
    workflow, without hard-coding it.
  * A CallTracker dedupes identical tool+args in the same run — the loop
    short-circuits the real call and feeds back a one-line nudge so the
    model picks a different next step instead of looping.
"""

import hashlib
import json
import re
from typing import Any, Dict, List, Optional

import requests

from .logger import get_logger
from .tool_base import REGISTRY, ToolRegistry
from .verification import VerificationTracker

log = get_logger("agent_loop")


_REQUIRED_SECTIONS = ("## Verified", "## Suspected", "## Checked", "## Still Unverified")


def _final_missing_sections(text: str) -> List[str]:
    """Return which required section headers are missing from the final answer."""
    low = (text or "").lower()
    return [s for s in _REQUIRED_SECTIONS if s.lower() not in low]


def _finalize(engine, verifier: VerificationTracker, text: str) -> str:
    """Stamp pending findings as unverified_maxattempts in the session."""
    from .session import current as current_session
    s = current_session()
    verifier.finalize(s.findings)
    return text

MAX_ITERS_DEFAULT = 10
MAX_TOOL_OUTPUT_CHARS = 4000


def _truncate(s: str, n: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    if s is None:
        return ""
    s = str(s)
    return s if len(s) <= n else s[:n] + f"\n...[truncated {len(s)-n} chars]"


_PLAN_PREAMBLE = """
TOOL PLANNING RULES:
- Chain tools; don't call them in isolation. Canonical web workflow:
  subdomain_enum -> http_probe -> dir_discover + cookie_audit + param_discover ->
  xss_test / sqli_test / lfi_test / ssrf_probe / cors_check / host_header_test on each reflected param.
- After each tool result, check the `next_steps` field. If it is present, pick the most relevant suggestion and call it. Do not stop after a single scan when findings carry suggestions.
- When a finding is medium or higher, VERIFY it — pick the next_steps entry that confirms the vector (e.g. param_discover => xss_test on that param).
- Before any auth tool (jwt_analyze, http_bruteforce, hash_crack), confirm you already have evidence it is the right target (a Set-Cookie, a JWT body, a captured hash).
- Never call the same tool with the same arguments twice. If a result was unhelpful, change inputs (new wordlist, new param, new payload) or pick a different tool.
- Session defaults: once the user named a target/url, you can omit host/url in later calls — the dispatcher injects session.target automatically.
- Final answer format (required): Markdown with `## Verified`, `## Suspected`, `## Unverified` sections, each as a severity-sorted bulleted list, then `## What I checked` with the full tool chain, then `## Not yet checked` for the gaps.
"""


class CallTracker:
    """Keeps a hash set of (tool, canonical-args) seen this run."""

    def __init__(self):
        self.seen: Dict[str, int] = {}
        self.order: List[str] = []

    @staticmethod
    def _key(name: str, args: Dict[str, Any]) -> str:
        try:
            canon = json.dumps(args or {}, sort_keys=True, default=str)
        except Exception:
            canon = repr(args)
        return hashlib.sha1(f"{name}::{canon}".encode()).hexdigest()

    def record(self, name: str, args: Dict[str, Any]) -> bool:
        """Return True if this call is a duplicate of one we already ran."""
        k = self._key(name, args)
        if k in self.seen:
            self.seen[k] += 1
            return True
        self.seen[k] = 1
        self.order.append(name)
        return False

    def dup_nudge(self, name: str) -> Dict[str, Any]:
        return {
            "ok": False,
            "error": "duplicate_call",
            "note": (f"tool `{name}` was already called with identical arguments in this run. "
                     f"pick a different tool or change the arguments. previous calls: {self.order[-6:]}"),
        }


def _dispatch(registry: ToolRegistry, name: str, args: Dict[str, Any],
              tracker: CallTracker, engine,
              verifier: "VerificationTracker" = None) -> Dict[str, Any]:
    """Shared dispatcher: dedup → fill session defaults → run → enrich → verify."""
    from .session import current as current_session
    from .followup import enrich
    tool = registry.get(name)
    if not tool:
        return {"ok": False, "error": f"unknown tool: {name}"}

    # Session-aware argument defaulting. Only fills *missing* fields; the
    # model always wins when it provided a value.
    s = current_session()
    args = dict(args or {})
    props = (tool.parameters or {}).get("properties", {}) or {}
    if "url"   in props and not args.get("url")   and s.base_url:  args["url"]   = s.base_url
    if "host"  in props and not args.get("host")  and s.target:    args["host"]  = s.target
    if "domain" in props and not args.get("domain") and s.target:  args["domain"] = s.target

    if tracker.record(name, args):
        _emit(engine, f"\x1b[31m⚠ dedup {name}\x1b[0m\r\n")
        return tracker.dup_nudge(name)

    # This call may verify something pending from a previous call.
    verified_ids: List[str] = []
    if verifier is not None:
        verified_ids = verifier.mark_verified_by_tool(name, args)

    _emit(engine, f"\x1b[33m⚙ {name}({_short(args)})\x1b[0m\r\n")
    result = tool.call(args)
    if isinstance(result, dict):
        try:
            result = enrich(name, result)
        except Exception:
            log.exception("enrich failed for %s", name)

    # Register NEW medium+ findings into the verifier with suggested tools.
    if verifier is not None and isinstance(result, dict):
        next_steps = result.get("next_steps") or []
        verify_with = list(dict.fromkeys(st.get("tool", "") for st in next_steps if st.get("tool")))
        verifier.register(name, result.get("findings") or [], verify_with)
        if verified_ids:
            result["verified_now"] = verified_ids
        pend = verifier.pending()
        if pend:
            result["pending_verifications"] = [
                {"fid": r["fid"], "severity": r["severity"], "title": r["title"],
                 "target": r["target"], "verify_with": r["verify_with"]}
                for r in pend[:6]
            ]
    return result


def _emit(engine, msg: str):
    cb = getattr(engine, "emit_callback", None)
    if cb:
        try:
            cb(msg)
        except Exception:
            pass


def run_agent(
    engine,
    user_message: str,
    registry: ToolRegistry = REGISTRY,
    max_iterations: int = MAX_ITERS_DEFAULT,
) -> str:
    """Entry point. engine is a ChatEngine. Returns final assistant text."""
    provider = (engine.provider or {}).get("type", "openrouter")
    log.info("agent start provider=%s mode=%s msg=%s", provider, engine.mode, user_message[:120])

    if engine.is_offline() or provider in ("ollama", "local"):
        return _react_text_loop(engine, user_message, registry, max_iterations)

    if provider == "anthropic":
        return _anthropic_loop(engine, user_message, registry, max_iterations)
    if provider in ("gemini",):
        return _gemini_loop(engine, user_message, registry, max_iterations)
    # openrouter / openai / deepseek all speak OpenAI function-calling
    return _openai_loop(engine, user_message, registry, max_iterations)


# ─── OpenAI-compatible (openrouter / openai / deepseek) ──────────────────────
def _openai_endpoint(engine):
    p = engine.provider or {}
    t = p.get("type", "openrouter")
    if t == "openrouter":
        return "https://openrouter.ai/api/v1/chat/completions", p.get("api_key", ""), {
            "HTTP-Referer": "https://github.com/cyberkallan/hexmind",
            "X-Title": "HexMind",
        }
    if t == "deepseek":
        return "https://api.deepseek.com/v1/chat/completions", p.get("api_key", ""), {}
    base = p.get("base_url", "https://api.openai.com/v1").rstrip("/")
    return f"{base}/chat/completions", p.get("api_key", ""), {}


def _openai_loop(engine, user_message, registry, max_iters):
    url, key, extra_headers = _openai_endpoint(engine)
    model = engine.provider.get("model", "openai/gpt-4o-mini")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", **extra_headers}

    tracker = CallTracker()
    verifier = VerificationTracker()
    sys_prompt = engine.build_system_prompt(user_message) + "\n\n" + _PLAN_PREAMBLE
    messages = [{"role": "system", "content": sys_prompt}]
    for h in engine.history[-12:]:
        messages.append({"role": h["role"], "content": h["content"]})
    messages.append({"role": "user", "content": user_message})

    engine.history.append({"role": "user", "content": user_message})
    tools = registry.openai()

    for i in range(max_iters):
        _emit(engine, f"\r\n\x1b[36m[agent iter {i+1}/{max_iters}]\x1b[0m\r\n")
        try:
            r = requests.post(url, headers=headers, json={
                "model": model, "messages": messages, "tools": tools,
                "tool_choice": "auto", "temperature": 0.3, "max_tokens": 2048,
            }, timeout=90)
        except Exception as e:
            log.exception("http error")
            return _finalize(engine, verifier, f"agent transport error: {e}")

        if r.status_code != 200:
            log.error("openai status=%s body=%s", r.status_code, r.text[:300])
            return _finalize(engine, verifier, f"provider {r.status_code}: {r.text[:200]}")

        data = r.json()
        msg = (data.get("choices") or [{}])[0].get("message", {})
        tool_calls = msg.get("tool_calls") or []
        content = msg.get("content") or ""

        if not tool_calls:
            # Would-be final answer. Enforce verification before accepting.
            pending = verifier.pending()
            missing = _final_missing_sections(content)
            if (pending or missing) and not verifier.forced_iter_used():
                verifier.consume_forced_iter()
                nudge = verifier.pending_prompt()
                if missing:
                    nudge += (f"\n\nFORMAT CHECK — your draft is missing these required "
                              f"sections: {', '.join(missing)}.")
                _emit(engine, "\r\n\x1b[31m⤷ forced verification pass\x1b[0m\r\n")
                messages.append({"role": "assistant", "content": content})
                messages.append({"role": "user", "content": nudge})
                continue
            final = content.strip() or "(empty response)"
            engine.history.append({"role": "assistant", "content": final})
            return _finalize(engine, verifier, final)

        messages.append({"role": "assistant", "content": content, "tool_calls": tool_calls})
        for tc in tool_calls:
            fn = tc.get("function", {})
            name = fn.get("name", "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:
                args = {}
            result = _dispatch(registry, name, args, tracker, engine, verifier)
            messages.append({
                "role": "tool", "tool_call_id": tc.get("id", ""),
                "name": name, "content": _truncate(json.dumps(result, default=str)),
            })

    final = "agent halted: max iterations reached"
    engine.history.append({"role": "assistant", "content": final})
    return _finalize(engine, verifier, final)


# ─── Anthropic ───────────────────────────────────────────────────────────────
def _anthropic_loop(engine, user_message, registry, max_iters):
    import anthropic  # type: ignore
    client = anthropic.Anthropic(api_key=engine.provider.get("api_key", ""))
    model = engine.provider.get("model", "claude-3-5-sonnet-latest")
    system = engine.build_system_prompt(user_message) + "\n\n" + _PLAN_PREAMBLE
    tools = registry.anthropic()
    tracker = CallTracker()
    verifier = VerificationTracker()

    messages: List[Dict[str, Any]] = []
    for h in engine.history[-12:]:
        messages.append({"role": h["role"], "content": h["content"]})
    messages.append({"role": "user", "content": user_message})
    engine.history.append({"role": "user", "content": user_message})

    for i in range(max_iters):
        _emit(engine, f"\r\n\x1b[36m[agent iter {i+1}/{max_iters}]\x1b[0m\r\n")
        resp = client.messages.create(
            model=model, system=system, tools=tools,
            messages=messages, max_tokens=2048,
        )
        tool_uses = [b for b in resp.content if getattr(b, "type", "") == "tool_use"]
        text_blocks = [getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text"]

        if not tool_uses:
            draft = "\n".join(text_blocks).strip() or "(empty response)"
            pending = verifier.pending()
            missing = _final_missing_sections(draft)
            if (pending or missing) and not verifier.forced_iter_used():
                verifier.consume_forced_iter()
                nudge = verifier.pending_prompt()
                if missing:
                    nudge += (f"\n\nFORMAT CHECK — your draft is missing: {', '.join(missing)}.")
                _emit(engine, "\r\n\x1b[31m⤷ forced verification pass\x1b[0m\r\n")
                messages.append({"role": "assistant", "content": resp.content})
                messages.append({"role": "user", "content": nudge})
                continue
            engine.history.append({"role": "assistant", "content": draft})
            return _finalize(engine, verifier, draft)

        messages.append({"role": "assistant", "content": resp.content})
        tool_results = []
        for tu in tool_uses:
            result = _dispatch(registry, tu.name, tu.input or {}, tracker, engine, verifier)
            tool_results.append({
                "type": "tool_result", "tool_use_id": tu.id,
                "content": _truncate(json.dumps(result, default=str)),
            })
        messages.append({"role": "user", "content": tool_results})

    final = "agent halted: max iterations reached"
    engine.history.append({"role": "assistant", "content": final})
    return _finalize(engine, verifier, final)


# ─── Gemini ──────────────────────────────────────────────────────────────────
def _gemini_loop(engine, user_message, registry, max_iters):
    import google.generativeai as genai  # type: ignore
    genai.configure(api_key=engine.provider.get("api_key", ""))
    model_name = engine.provider.get("model", "gemini-2.5-flash")
    system = engine.build_system_prompt(user_message) + "\n\n" + _PLAN_PREAMBLE
    tools = [{"function_declarations": registry.gemini()}]
    tracker = CallTracker()
    verifier = VerificationTracker()

    model = genai.GenerativeModel(model_name, system_instruction=system, tools=tools)
    chat = model.start_chat(history=[])
    engine.history.append({"role": "user", "content": user_message})

    sent: Any = user_message
    for i in range(max_iters):
        _emit(engine, f"\r\n\x1b[36m[agent iter {i+1}/{max_iters}]\x1b[0m\r\n")
        resp = chat.send_message(sent)
        parts = resp.candidates[0].content.parts if resp.candidates else []
        fcalls = [p.function_call for p in parts if getattr(p, "function_call", None) and p.function_call.name]
        if not fcalls:
            draft = (resp.text or "").strip() or "(empty response)"
            pending = verifier.pending()
            missing = _final_missing_sections(draft)
            if (pending or missing) and not verifier.forced_iter_used():
                verifier.consume_forced_iter()
                nudge = verifier.pending_prompt()
                if missing:
                    nudge += f"\n\nFORMAT CHECK — missing: {', '.join(missing)}."
                _emit(engine, "\r\n\x1b[31m⤷ forced verification pass\x1b[0m\r\n")
                sent = nudge
                continue
            engine.history.append({"role": "assistant", "content": draft})
            return _finalize(engine, verifier, draft)

        fr_parts = []
        for fc in fcalls:
            args = dict(fc.args) if fc.args else {}
            result = _dispatch(registry, fc.name, args, tracker, engine, verifier)
            fr_parts.append({"function_response": {"name": fc.name, "response": result}})
        sent = fr_parts

    final = "agent halted: max iterations reached"
    engine.history.append({"role": "assistant", "content": final})
    return final


# ─── ReAct text fallback (ollama / offline / unknown) ───────────────────────
_REACT_SYSTEM = """You are an agent with access to tools. On each turn, respond with EXACTLY one JSON object on a single line, no markdown:

  {"tool": "<name>", "args": {...}}        -> call a tool
  {"final": "<answer>"}                    -> stop and answer

Tools available:
{catalog}

Rules:
- Only valid JSON. No prose outside the JSON.
- One tool call per turn. Wait for the observation before the next.
- Use {"final": ...} when you have the answer.
"""


def _react_text_loop(engine, user_message, registry, max_iters):
    catalog = registry.text_catalog()
    sys_prompt = (_REACT_SYSTEM.format(catalog=catalog)
                  + "\n\n" + _PLAN_PREAMBLE
                  + "\n\n" + engine.build_system_prompt(user_message))
    tracker = CallTracker()
    verifier = VerificationTracker()

    convo = [{"role": "user", "content": user_message}]
    engine.history.append({"role": "user", "content": user_message})

    for i in range(max_iters):
        _emit(engine, f"\r\n\x1b[36m[agent iter {i+1}/{max_iters}]\x1b[0m\r\n")
        reply = _plain_complete(engine, sys_prompt, convo)
        parsed = _extract_json(reply)
        if not parsed:
            engine.history.append({"role": "assistant", "content": reply})
            return _finalize(engine, verifier, reply)

        if "final" in parsed:
            final = str(parsed["final"])
            pending = verifier.pending()
            missing = _final_missing_sections(final)
            if (pending or missing) and not verifier.forced_iter_used():
                verifier.consume_forced_iter()
                nudge = verifier.pending_prompt()
                if missing:
                    nudge += f"\n\nFORMAT CHECK — missing: {', '.join(missing)}."
                _emit(engine, "\r\n\x1b[31m⤷ forced verification pass\x1b[0m\r\n")
                convo.append({"role": "assistant", "content": reply})
                convo.append({"role": "user", "content": nudge})
                continue
            engine.history.append({"role": "assistant", "content": final})
            return _finalize(engine, verifier, final)

        name = parsed.get("tool", "")
        args = parsed.get("args", {}) or {}
        obs = _dispatch(registry, name, args, tracker, engine, verifier)

        convo.append({"role": "assistant", "content": reply})
        convo.append({"role": "user", "content": f"Observation: {_truncate(json.dumps(obs, default=str))}"})

    final = "agent halted: max iterations reached"
    engine.history.append({"role": "assistant", "content": final})
    return _finalize(engine, verifier, final)


def _plain_complete(engine, system_prompt: str, convo: list) -> str:
    """Call the provider as a plain chat (no tool calls) for ReAct fallback."""
    p = engine.provider or {}
    t = p.get("type", "openrouter")

    if engine.is_offline() or t in ("ollama", "local"):
        try:
            if engine.offline_brain.local_llm_ready():
                prompt = system_prompt + "\n\n" + "\n".join(f"{m['role']}: {m['content']}" for m in convo)
                return engine.offline_brain.get_local_llm().generate(prompt)
        except Exception:
            log.exception("local llm failed")
        return engine.offline_brain.respond(convo[-1]["content"])

    # OpenAI-compat plain path
    url, key, extra = _openai_endpoint(engine)
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", **extra}
    messages = [{"role": "system", "content": system_prompt}] + convo
    try:
        r = requests.post(url, headers=headers, json={
            "model": p.get("model", "openai/gpt-4o-mini"),
            "messages": messages, "temperature": 0.2, "max_tokens": 1024,
        }, timeout=60)
        if r.status_code == 200:
            return (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
    except Exception:
        log.exception("plain complete http error")
    return ""


_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def _extract_json(text: str) -> Optional[dict]:
    text = (text or "").strip()
    if not text:
        return None
    m = _JSON_RE.search(text)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def _short(x, n=120):
    s = repr(x)
    return s if len(s) <= n else s[:n] + "..."
