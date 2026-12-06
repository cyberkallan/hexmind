"""Session + reporting tools the agent (and user) can invoke."""

from pathlib import Path
from typing import Any, Dict

from .findings import highest
from .report import render_markdown, render_terminal, export_json
from .session import current as current_session
from .tool_base import Tool, register


# ── set_target ──────────────────────────────────────────────────────────────
def set_target(target: str) -> Dict[str, Any]:
    """Pin a target for the rest of the session. URL or hostname."""
    s = current_session()
    s.set_target(target)
    return {"ok": True, "target": s.target, "base_url": s.base_url,
            "note": "subsequent tool calls can omit host/url — defaults injected from session"}


register(Tool(
    name="set_target",
    description="Pin the session target (hostname or URL). Subsequent tools default to it.",
    parameters={"type": "object", "properties": {
        "target": {"type": "string", "description": "hostname like `example.com` or URL like `https://example.com/`"},
    }, "required": ["target"]},
    run=set_target, tags=["session"],
))


# ── session_summary ────────────────────────────────────────────────────────
def session_summary() -> Dict[str, Any]:
    """Return current session state: target, endpoints, params, findings."""
    s = current_session()
    summary = s.summary()
    summary["endpoints"] = s.endpoints[:50]
    summary["params"] = s.params
    summary["open_ports"] = s.open_ports
    summary["recent_findings"] = s.findings[-10:]
    return {"ok": True, **summary}


register(Tool(
    name="session_summary",
    description="Return the current session: target, discovered endpoints, params, findings.",
    parameters={"type": "object", "properties": {}},
    run=session_summary, tags=["session"],
))


# ── report_gen ──────────────────────────────────────────────────────────────
def report_gen(fmt: str = "markdown", out_path: str = "",
               include_info: bool = False) -> Dict[str, Any]:
    """Build a report from every finding recorded in this session."""
    s = current_session()
    findings = s.findings if include_info else [f for f in s.findings if f.get("severity") != "info"]
    meta = {
        "target": s.target or s.base_url,
        "session_id": s.id,
        "endpoints": s.endpoints,
        "params": s.params,
        "open_ports": s.open_ports,
    }
    if fmt == "terminal":
        return {"ok": True, "format": "terminal",
                "report": render_terminal(findings, meta),
                "max_severity": highest(findings), "count": len(findings)}
    if fmt == "json":
        path = out_path or str(Path.home() / ".hexmind" / "sessions" / f"{s.id}-report.json")
        return {"ok": True, "format": "json", **export_json(findings, path, meta)}
    # markdown (default)
    md = render_markdown(findings, meta)
    if out_path:
        Path(out_path).write_text(md)
        return {"ok": True, "format": "markdown", "path": out_path,
                "max_severity": highest(findings), "count": len(findings)}
    return {"ok": True, "format": "markdown", "report": md,
            "max_severity": highest(findings), "count": len(findings)}


register(Tool(
    name="report_gen",
    description="Generate a grouped report (markdown/terminal/json) from session findings.",
    parameters={"type": "object", "properties": {
        "fmt": {"type": "string", "enum": ["markdown", "terminal", "json"], "default": "markdown"},
        "out_path": {"type": "string", "description": "write to file instead of returning body"},
        "include_info": {"type": "boolean", "default": False,
                         "description": "include info-level findings in the report"},
    }},
    run=report_gen, tags=["report"],
))
