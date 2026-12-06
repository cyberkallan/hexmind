"""Import this module to populate the global tool REGISTRY with all phase-2 tools.

Side-effect import: each tools_* module calls `register(Tool(...))` at import time.
"""

from . import tools_recon   # noqa: F401
from . import tools_web     # noqa: F401
from . import tools_auth    # noqa: F401
from . import tools_postex  # noqa: F401
from . import tools_util    # noqa: F401
from . import tools_session # noqa: F401

from .tool_base import REGISTRY

# Scanner-style tools (emit findings[]). Everything else is a utility/helper.
_SCANNERS = {
    "port_scan", "subdomain_enum", "http_probe", "dir_discover",
    "xss_test", "sqli_test", "lfi_test", "open_redirect_test", "ssrf_probe",
    "cors_check", "host_header_test", "param_discover", "file_upload_test",
    "jwt_analyze", "cookie_audit", "linux_privesc_scan", "secret_scan",
}
for _t in REGISTRY.all():
    _t.produces_findings = _t.name in _SCANNERS

__all__ = ["REGISTRY"]
