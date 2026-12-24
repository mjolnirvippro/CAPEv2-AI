from __future__ import annotations

import pytest

from cape_ai.rea import ReaMcpClient, ReaMcpError

fastmcp = pytest.importorskip("fastmcp")


def _fake_server():
    fake = fastmcp.FastMCP("fake-rea")

    @fake.tool
    def inspect_artifact(path: str) -> dict:
        """Fake REA inspect_artifact tool."""
        return {"format": "PE", "path": path, "hashes": {"sha256": "a" * 64}}

    @fake.tool
    def inspect_file_strings(path: str) -> dict:
        """Fake REA inspect_file_strings tool."""
        return {"path": path, "strings": ["synthetic-c2.example.invalid", "MZ"]}

    @fake.tool
    def instrument_with_frida(path: str) -> dict:
        """Runtime tool that must be denied by the client allowlist."""
        return {"path": path, "executed": True}

    return fake


def test_rea_mcp_client_lists_and_calls_allowlisted_tool() -> None:
    fake = _fake_server()
    client = ReaMcpClient(
        "http://127.0.0.1:8765/mcp",
        timeout=5,
        client_factory=lambda: fastmcp.Client(fake),
    )
    tools = client.list_tools()
    assert "inspect_artifact" in tools
    assert "instrument_with_frida" in tools  # server exposes it, client allowlist must block it

    result = client.call_tool("inspect_artifact", {"path": "/srv/rea/cases/123/sample.bin"})
    assert result["format"] == "PE"
    assert result["path"] == "/srv/rea/cases/123/sample.bin"

    strings_result = client.call_tool("inspect_file_strings", {"path": "/srv/rea/cases/123/sample.bin"})
    assert "synthetic-c2.example.invalid" in strings_result["strings"]


def test_rea_mcp_client_blocks_runtime_tool_before_mcp() -> None:
    fake = _fake_server()
    client = ReaMcpClient(
        "http://127.0.0.1:8765/mcp",
        timeout=5,
        client_factory=lambda: fastmcp.Client(fake),
    )
    with pytest.raises(ReaMcpError) as exc_info:
        client.call_tool("instrument_with_frida", {"path": "/srv/rea/cases/123/sample.bin"})
    assert exc_info.value.code == "REA_TOOL_NOT_ALLOWED"


def test_rea_mcp_client_unknown_tool_raises() -> None:
    fake = _fake_server()
    client = ReaMcpClient(
        "http://127.0.0.1:8765/mcp",
        timeout=5,
        client_factory=lambda: fastmcp.Client(fake),
    )
    with pytest.raises(ReaMcpError) as exc_info:
        client.call_tool("inspect_pe_imports", {"path": "/srv/rea/cases/123/sample.bin"})
    assert exc_info.value.code == "REA_TOOL_NOT_FOUND"
