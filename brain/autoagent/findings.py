"""
Common finding structure + severity vocabulary for every tool that reports
issues. One shape so the agent (and the human reader) can reason over results
from any tool uniformly.

Severity model (CVSS-adjacent, intentionally coarse):
  info      — informational, no risk by itself
  low       — small defect / defense-in-depth miss
  medium    — real misconfig or reflection w/o direct exploit
  high      — direct exploit possible without chaining
  critical  — remote, unauthenticated, high-impact

A finding is a plain dict so it serialises through every provider path
without pydantic/json-schema friction:

  {
    "severity": "high",
    "title":    "reflected XSS on ?q=",
    "evidence": "<script>__hxm123__</script> echoed raw at offset 2340",
    "target":   "http://x.test/search?q=...",
    "cwe":      "CWE-79",            # optional
    "ref":      "https://...",       # optional
    "fix":      "html-escape param", # optional
    "details":  {...}                # tool-specific raw dict, optional
  }
"""

from typing import Any, Dict, List

SEVERITY = ("info", "low", "medium", "high", "critical")
_SEV_RANK = {s: i for i, s in enumerate(SEVERITY)}


def finding(severity: str, title: str, evidence: str = "",
            target: str = "", cwe: str = "", ref: str = "",
            fix: str = "", details: Dict[str, Any] = None) -> Dict[str, Any]:
    """Build a finding dict. Validates severity."""
    if severity not in _SEV_RANK:
        raise ValueError(f"bad severity: {severity}")
    out = {"severity": severity, "title": title, "evidence": evidence}
    if target:  out["target"]  = target
    if cwe:     out["cwe"]     = cwe
    if ref:     out["ref"]     = ref
    if fix:     out["fix"]     = fix
    if details: out["details"] = details
    return out


def highest(findings: List[Dict[str, Any]]) -> str:
    """Return the highest severity label present, or 'info' if empty."""
    if not findings:
        return "info"
    return max(findings, key=lambda f: _SEV_RANK.get(f.get("severity", "info"), 0))["severity"]


def sort_findings(findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Sort descending by severity, stable."""
    return sorted(findings, key=lambda f: -_SEV_RANK.get(f.get("severity", "info"), 0))


def tool_result(tool: str, target: str, findings: List[Dict[str, Any]],
                **extra) -> Dict[str, Any]:
    """Standard envelope for any scanner-style tool."""
    findings = sort_findings(findings or [])
    return {
        "ok": True,
        "tool": tool,
        "target": target,
        "findings": findings,
        "count": len(findings),
        "max_severity": highest(findings),
        **extra,
    }


def render_table(findings: List[Dict[str, Any]]) -> str:
    """Compact human-readable table, used by the end-to-end test harness."""
    if not findings:
        return "  (no findings)"
    rows = []
    for f in sort_findings(findings):
        sev = f.get("severity", "info").upper()
        title = f.get("title", "")
        ev = (f.get("evidence", "") or "").replace("\n", " ")
        if len(ev) > 80:
            ev = ev[:80] + "…"
        rows.append(f"  [{sev:<8}] {title}\n            {ev}" if ev else f"  [{sev:<8}] {title}")
    return "\n".join(rows)
