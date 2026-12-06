"""
HexMind Tool system — real tool interface for the agent.
A Tool is a python callable with:
  - name, description
  - JSON-Schema parameters
  - .run(**kwargs) -> structured dict

ToolRegistry stores tools and exports provider-native schemas.
"""

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .logger import get_logger

log = get_logger("tools")


@dataclass
class Tool:
    name: str
    description: str
    parameters: Dict[str, Any]           # JSON Schema object
    run: Callable[..., Dict[str, Any]]
    dangerous: bool = False
    tags: List[str] = field(default_factory=list)
    produces_findings: bool = False       # scanner-style — emits findings[]

    def openai_schema(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def anthropic_schema(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.parameters,
        }

    def gemini_schema(self) -> Dict[str, Any]:
        # Gemini uses OpenAPI-ish — accept same JSON Schema.
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }

    def call(self, args: Dict[str, Any]) -> Dict[str, Any]:
        try:
            log.info("tool.call %s args=%s", self.name, _short(args))
            result = self.run(**(args or {}))
            if not isinstance(result, dict):
                result = {"ok": True, "result": result}
            return result
        except TypeError as e:
            return {"ok": False, "error": f"bad arguments: {e}"}
        except Exception as e:
            log.exception("tool %s failed", self.name)
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def _short(x: Any, n: int = 200) -> str:
    s = repr(x)
    return s if len(s) <= n else s[:n] + "..."


class ToolRegistry:
    def __init__(self):
        self._tools: Dict[str, Tool] = {}

    def register(self, tool: Tool) -> Tool:
        if tool.name in self._tools:
            log.warning("overriding existing tool: %s", tool.name)
        self._tools[tool.name] = tool
        return tool

    def get(self, name: str) -> Optional[Tool]:
        return self._tools.get(name)

    def names(self) -> List[str]:
        return list(self._tools)

    def all(self) -> List[Tool]:
        return list(self._tools.values())

    def openai(self) -> List[Dict[str, Any]]:
        return [t.openai_schema() for t in self._tools.values()]

    def anthropic(self) -> List[Dict[str, Any]]:
        return [t.anthropic_schema() for t in self._tools.values()]

    def gemini(self) -> List[Dict[str, Any]]:
        return [t.gemini_schema() for t in self._tools.values()]

    def text_catalog(self) -> str:
        """Plain-text fallback for providers without tool-calling."""
        lines = ["Available tools:"]
        for t in self._tools.values():
            props = t.parameters.get("properties", {})
            arg_list = ", ".join(f"{k}:{v.get('type','any')}" for k, v in props.items())
            lines.append(f"- {t.name}({arg_list}) — {t.description}")
        return "\n".join(lines)


# Single global registry used by the agent loop.
REGISTRY = ToolRegistry()


def register(tool: Tool) -> Tool:
    return REGISTRY.register(tool)
