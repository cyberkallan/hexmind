"""
AutoAgent: File Surfer
Autonomous filesystem navigation via the sandboxed shell_run + secret_scan tools.
"""

from pathlib import Path

from .agent_loop import run_agent
from .tool_base import REGISTRY
from . import tools_builtin  # noqa: F401 — populate REGISTRY


class FileSurferAgent:
    def __init__(self, engine, start_dir=None):
        self.engine = engine
        self.current_dir = Path(start_dir) if start_dir else Path.cwd()

    def surf(self, goal: str) -> str:
        if self.engine.emit_callback:
            self.engine.emit_callback(f"\r\n\x1b[35m[File Surfer] {goal}\x1b[0m\r\n")

        prompt = (
            f"Goal: {goal}\n"
            f"Start directory: {self.current_dir.absolute()}\n\n"
            "Use the tools available to you:\n"
            "- `shell_run` for `ls`, `grep`, `find`, `cat`, `head` (sandbox-pinned cwd)\n"
            "- `secret_scan` to scan files or whole directories for exposed credentials\n"
            "Work step by step. Prefer `grep -R` and `secret_scan` over `cat` on big trees. "
            "Stop as soon as you can answer the goal."
        )

        original_mode = self.engine.mode
        self.engine.mode = "Hacker Mode"
        try:
            result = run_agent(self.engine, prompt, REGISTRY, max_iterations=10)
        finally:
            self.engine.mode = original_mode

        if self.engine.emit_callback:
            self.engine.emit_callback("\r\n\x1b[32m✔ [File Surfer] done.\x1b[0m\r\n")
        return result


def run_file_surfer(engine, goal: str, path: str = None) -> str:
    return FileSurferAgent(engine, path).surf(goal)
