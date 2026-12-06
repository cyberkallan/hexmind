"""Quick smoke test of the new tool system.

usage:
    python -m scripts.demo_agent list
    python -m scripts.demo_agent call port_scan '{"host":"scanme.nmap.org","ports":"22,80"}'
    python -m scripts.demo_agent call payload_encode '{"data":"<script>alert(1)</script>"}'
"""

import json
import sys

from brain.autoagent import tools_builtin  # registers all tools
from brain.autoagent.tool_base import REGISTRY


def main():
    if len(sys.argv) < 2 or sys.argv[1] == "list":
        print(REGISTRY.text_catalog())
        return
    if sys.argv[1] == "call" and len(sys.argv) >= 3:
        name = sys.argv[2]
        args = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
        tool = REGISTRY.get(name)
        if not tool:
            print(f"unknown tool: {name}"); sys.exit(2)
        print(json.dumps(tool.call(args), indent=2, default=str))
        return
    print(__doc__); sys.exit(2)


if __name__ == "__main__":
    main()
