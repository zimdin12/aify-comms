"""Catch a missing SDK or a failed mount even when application startup tolerates it."""

from pathlib import Path

from service.tests.test_mcp_http_names_its_caller_by_header import _load_transport

REPO = Path(__file__).resolve().parents[2]
REQUIREMENTS = REPO / "service" / "requirements.txt"
SSE_SERVER = REPO / "mcp" / "sse_server.py"


def test_the_sse_server_module_is_still_shipped():
    """Anti-vacuity: if the file were gone, every assertion below would be about nothing."""
    assert SSE_SERVER.exists(), "mcp/sse_server.py is the transport; it must be in the image"
    assert callable(_load_transport().setup_mcp_server)


def test_the_mcp_dependency_is_bounded_above():
    """`>=1.3.0` let a major version through and deleted the API this file imports.

    A lower bound with no ceiling is not a pin: it is a promise to accept whatever upstream does next.
    """
    text = REQUIREMENTS.read_text(encoding="utf-8")
    lines = [l.strip() for l in text.splitlines() if l.strip().lower().startswith("mcp")]
    assert lines, "mcp is not declared in service/requirements.txt"
    for line in lines:
        assert "<" in line, f"{line!r} has no upper bound"


def test_the_installed_sdk_can_build_the_service_transport():
    from fastapi import FastAPI
    app = FastAPI()
    module = _load_transport()
    lifetime = module.setup_mcp_server(app)
    assert hasattr(lifetime, "__aenter__")
    assert any(route.path == "/mcp" for route in app.routes)
