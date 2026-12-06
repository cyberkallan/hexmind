"""
Report generator for a list of findings. Three outputs:

  render_terminal(findings) -> str (ANSI, ready to print)
  render_markdown(findings, meta) -> str
  export_json(findings, path, meta) -> dict

Grouped by severity (critical first) and by target. Also used by the
`report_gen` tool so the agent can emit a full report at the end of a run.
"""

import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .findings import highest, sort_findings
from .session import current as current_session

_SEV_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
_SEV_COLOR = {
    "critical": "\x1b[1;31m",
    "high":     "\x1b[31m",
    "medium":   "\x1b[33m",
    "low":      "\x1b[36m",
    "info":     "\x1b[2m",
}
_RESET = "\x1b[0m"
_BOLD = "\x1b[1m"


# ── grouping helpers ────────────────────────────────────────────────────────
def _group(findings: List[Dict[str, Any]], key: str) -> Dict[str, List[Dict[str, Any]]]:
    g: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for f in findings:
        g[f.get(key, "")].append(f)
    return g


def _stats(findings: List[Dict[str, Any]]) -> Dict[str, int]:
    out = {s: 0 for s in ("info", "low", "medium", "high", "critical")}
    for f in findings:
        sev = f.get("severity", "info")
        if sev in out:
            out[sev] += 1
    return out


# ── terminal ────────────────────────────────────────────────────────────────
def render_terminal(findings: List[Dict[str, Any]], meta: Optional[Dict[str, Any]] = None) -> str:
    meta = meta or {}
    lines: List[str] = []
    lines.append(f"{_BOLD}HexMind report{_RESET}")
    if meta.get("target"):
        lines.append(f"  target     : {meta['target']}")
    if meta.get("session_id"):
        lines.append(f"  session    : {meta['session_id']}")
    stats = _stats(findings)
    stat_line = " ".join(f"{_SEV_COLOR[s]}{stats[s]} {s}{_RESET}"
                         for s in ("critical", "high", "medium", "low", "info") if stats[s])
    lines.append(f"  findings   : {stat_line or 'none'}")
    lines.append(f"  worst      : {_SEV_COLOR[highest(findings)]}{highest(findings).upper()}{_RESET}")
    lines.append("")

    by_sev = _group(sort_findings(findings), "severity")
    for sev in ("critical", "high", "medium", "low", "info"):
        items = by_sev.get(sev) or []
        if not items:
            continue
        lines.append(f"{_SEV_COLOR[sev]}── {sev.upper()}  ({len(items)}){_RESET}")
        # sub-group by target inside a severity bucket
        for target, group in _group(items, "target").items():
            if target:
                lines.append(f"  {_BOLD}{target}{_RESET}")
            for f in group:
                title = f.get("title", "")
                tool = f.get("tool") or ""
                tag = f"  [{tool}] " if tool else "  "
                lines.append(f"{tag}{title}")
                ev = f.get("evidence")
                if ev:
                    snippet = str(ev).replace("\n", " ")
                    if len(snippet) > 120:
                        snippet = snippet[:120] + "…"
                    lines.append(f"      ↳ {snippet}")
                if f.get("fix"):
                    lines.append(f"      ↳ fix: {f['fix']}")
        lines.append("")
    return "\n".join(lines)


# ── markdown ────────────────────────────────────────────────────────────────
def render_markdown(findings: List[Dict[str, Any]], meta: Optional[Dict[str, Any]] = None) -> str:
    meta = meta or {}
    lines: List[str] = []
    lines.append(f"# HexMind report — {meta.get('target') or 'unspecified target'}")
    lines.append("")
    lines.append(f"* **Session**: `{meta.get('session_id', '')}`")
    lines.append(f"* **Generated**: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    stats = _stats(findings)
    lines.append(f"* **Summary**: " + ", ".join(
        f"{stats[s]} {s}" for s in ("critical", "high", "medium", "low", "info") if stats[s]
    ) or "* **Summary**: no findings")
    lines.append(f"* **Max severity**: **{highest(findings).upper()}**")

    # Optional meta blocks
    if meta.get("endpoints"):
        lines.append("")
        lines.append("## Endpoints discovered")
        for u in meta["endpoints"]:
            lines.append(f"- `{u}`")
    if meta.get("params"):
        lines.append("")
        lines.append("## Reflected parameters")
        lines.append(", ".join(f"`{p}`" for p in meta["params"]))
    if meta.get("open_ports"):
        lines.append("")
        lines.append("## Open ports")
        for p in meta["open_ports"]:
            banner = (p.get("banner") or "")[:60]
            lines.append(f"- `{p.get('host', '')}:{p.get('port')}` ({p.get('service', '?')}) {banner}")

    lines.append("")
    lines.append("## Findings")
    by_sev = _group(sort_findings(findings), "severity")
    for sev in ("critical", "high", "medium", "low", "info"):
        items = by_sev.get(sev) or []
        if not items:
            continue
        lines.append(f"### {sev.upper()} ({len(items)})")
        for target, group in _group(items, "target").items():
            lines.append(f"**Target**: `{target or '-'}`")
            for f in group:
                title = f.get("title", "")
                tool = f.get("tool") or ""
                cwe = f.get("cwe")
                tag = f"`{tool}`" if tool else ""
                head = f"- {tag} **{title}**"
                if cwe:
                    head += f" _({cwe})_"
                lines.append(head)
                if f.get("evidence"):
                    lines.append(f"  - Evidence: `{f['evidence']}`")
                if f.get("fix"):
                    lines.append(f"  - Fix: {f['fix']}")
            lines.append("")
    return "\n".join(lines)


# ── json ────────────────────────────────────────────────────────────────────
def export_json(findings: List[Dict[str, Any]], path: str,
                meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    meta = meta or {}
    doc = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "target": meta.get("target", ""),
        "session_id": meta.get("session_id", ""),
        "stats": _stats(findings),
        "max_severity": highest(findings),
        "findings": sort_findings(findings),
        "endpoints": meta.get("endpoints", []),
        "params": meta.get("params", []),
        "open_ports": meta.get("open_ports", []),
    }
    Path(path).write_text(json.dumps(doc, indent=2, default=str))
    return {"ok": True, "path": path, "stats": doc["stats"], "max_severity": doc["max_severity"]}


# ── convenience: build-report-from-session ──────────────────────────────────
def report_from_session(session=None, fmt: str = "terminal",
                        out_path: str = "") -> Any:
    s = session or current_session()
    findings = s.findings
    meta = s.summary()
    meta["endpoints"] = s.endpoints
    meta["params"] = s.params
    meta["open_ports"] = s.open_ports
    if fmt == "markdown":
        return render_markdown(findings, meta)
    if fmt == "json":
        if not out_path:
            out_path = str(Path.home() / ".hexmind" / "sessions" / f"{s.id}-report.json")
        return export_json(findings, out_path, meta)
    return render_terminal(findings, meta)
