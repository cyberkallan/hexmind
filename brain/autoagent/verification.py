"""
Forced verification layer.

Rule: every medium+ finding must be verified by at least one follow-up tool
call, OR the agent must explicitly acknowledge it as unverified before it is
allowed to produce the final answer.

How it works:
- When a tool returns findings, each medium+ finding gets a stable `fid`
  (sha1 of tool|title|evidence|target), a `verification_status` field
  ("unverified"), and a list of `verify_with` tool names drawn from the
  tool's `next_steps` suggestions.
- A process-local VerificationTracker keeps (fid, pending) rows.
- After each tool call we try to mark findings as `verified` by matching
  future tool calls' targets+params back to the pending findings.
- Before the agent loop allows a final answer, `pending()` is checked. Any
  rows left over cause ONE forced extra iteration where the agent is told
  exactly: "N findings are unverified. Either call <tool>(<args>) to verify,
  or mark each one 'unverified: <reason>' in your final answer."
- After that forced iteration the agent's output is accepted whatever it
  says — anything unresolved is then marked `verification_status:
  "unverified_maxattempts"` so the final report is honest.
"""

import hashlib
import threading
from typing import Any, Dict, List, Optional

from .logger import get_logger

log = get_logger("verify")

_SEV_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
_VERIFY_FROM_SEV = "medium"   # cutoff: medium+ requires verification


def finding_id(tool: str, f: Dict[str, Any]) -> str:
    seed = f"{tool}|{f.get('title','')}|{f.get('evidence','')}|{f.get('target','')}"
    return "fid_" + hashlib.sha1(seed.encode()).hexdigest()[:12]


class VerificationTracker:
    """Pending verification rows for the current agent run."""

    def __init__(self):
        self._pending: Dict[str, Dict[str, Any]] = {}
        self._verified: Dict[str, Dict[str, Any]] = {}
        self._forced_iter_used: bool = False
        self._lock = threading.Lock()

    # ── add / discover ────────────────────────────────────────────────────
    def register(self, tool: str, findings: List[Dict[str, Any]],
                 verify_with: List[str]) -> None:
        """Tag + record every medium+ finding this tool emitted."""
        cutoff = _SEV_RANK[_VERIFY_FROM_SEV]
        for f in findings or []:
            sev = f.get("severity", "info")
            if _SEV_RANK.get(sev, 0) < cutoff:
                continue
            fid = finding_id(tool, f)
            f["fid"] = fid
            f["verification_status"] = f.get("verification_status", "unverified")
            f["verify_with"] = list(dict.fromkeys(verify_with))[:4]
            with self._lock:
                if fid not in self._verified and fid not in self._pending:
                    self._pending[fid] = {
                        "fid": fid, "tool": tool,
                        "severity": sev, "title": f.get("title", ""),
                        "target": f.get("target", ""),
                        "verify_with": f["verify_with"],
                        "attempts": 0,
                    }

    def mark_verified_by_tool(self, tool_name: str, args: Dict[str, Any]) -> List[str]:
        """Any pending row whose `verify_with` lists this tool AND whose
        target overlaps the tool's args is considered verified."""
        verified_ids = []
        tgt_hint = (str(args.get("url", "")) + "|" + str(args.get("target", ""))
                    + "|" + str(args.get("param", "")))
        with self._lock:
            for fid, row in list(self._pending.items()):
                row["attempts"] += 1
                if tool_name not in row["verify_with"]:
                    continue
                # loose match: any token of the pending target appears in the args
                target = (row.get("target") or "").lower()
                hit = False
                if target:
                    for token in (target.replace("://", " ").replace("?", " ")
                                      .replace("&", " ").replace("=", " ").split()):
                        if len(token) >= 4 and token in tgt_hint.lower():
                            hit = True; break
                else:
                    hit = True  # no target → accept any matching tool
                if hit:
                    self._verified[fid] = {**row, "verified_by": tool_name}
                    del self._pending[fid]
                    verified_ids.append(fid)
        if verified_ids:
            log.info("verified %d finding(s) via %s", len(verified_ids), tool_name)
        return verified_ids

    # ── query ─────────────────────────────────────────────────────────────
    def pending(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._pending.values())

    def verified(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._verified.values())

    def forced_iter_used(self) -> bool:
        return self._forced_iter_used

    def consume_forced_iter(self) -> None:
        self._forced_iter_used = True

    # ── end-of-run finalization ──────────────────────────────────────────
    def finalize(self, all_findings: List[Dict[str, Any]]) -> None:
        """After the agent finishes, stamp any still-pending finding with
        verification_status='unverified_maxattempts' on the real finding
        objects so the report is honest."""
        with self._lock:
            still = set(self._pending)
            verified = set(self._verified)
        for f in all_findings or []:
            fid = f.get("fid")
            if not fid:
                continue
            if fid in verified:
                f["verification_status"] = "verified"
            elif fid in still:
                f["verification_status"] = "unverified_maxattempts"

    # ── nudge builder ─────────────────────────────────────────────────────
    def pending_prompt(self) -> str:
        rows = self.pending()
        if not rows:
            return ""
        lines = [
            "FORCED VERIFICATION PASS — you tried to finish, but these medium+ findings are unverified:",
        ]
        for r in rows[:12]:
            tools = ", ".join(r["verify_with"]) or "(no suggested tool — pick the most relevant scanner)"
            lines.append(f"- [{r['severity'].upper()}] {r['title']}")
            lines.append(f"    target: {r['target']}")
            lines.append(f"    verify by calling one of: {tools}")
        lines.append("")
        lines.append("ACT NOW — do one of:")
        lines.append("  A) Call a verification tool on each pending finding.")
        lines.append("  B) If you cannot verify, write the final answer and put each unresolved")
        lines.append("     finding under '## Still Unverified / Gaps' with a one-sentence reason.")
        lines.append("Do NOT emit a final answer that lists medium+ findings as Verified without a")
        lines.append("follow-up tool call confirming them.")
        return "\n".join(lines)
