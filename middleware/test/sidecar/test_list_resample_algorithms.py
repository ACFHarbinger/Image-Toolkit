"""The bridge method convert.list_resample_algorithms matches the contract (#1144)."""

from __future__ import annotations

import io
from typing import Any

from middleware.src.bridge import PROTOCOL_NAME
from middleware.src.sidecar.server import SidecarServer


def _request(server: SidecarServer, method: str, params: dict[str, Any], request_id: str) -> dict[str, Any]:
    return server.handle_frame({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})  # type: ignore[return-value]


def _server() -> SidecarServer:
    server = SidecarServer(stdout=io.StringIO())
    handshake = _request(
        server,
        "system.handshake",
        {"protocol": PROTOCOL_NAME, "client": {"name": "pytest", "version": "1.0.0"}},
        "handshake",
    )
    assert "convert" in handshake["result"]["capabilities"]
    return server


def test_list_resample_algorithms_returns_the_reason_and_on_demand(monkeypatch) -> None:
    reason = "weights are not cached and gif_upscale.weights_policy is offline."
    monkeypatch.setattr(
        "middleware.src.services.media.subtabs.list_resample_algorithms",
        lambda: {
            "success": True,
            "algorithms": [
                {"id": "lanczos", "content": "any", "kind": "classical", "available": True, "reason": ""},
                {
                    "id": "realesrgan-anime-6b",
                    "content": "anime",
                    "kind": "neural",
                    "available": False,
                    "reason": reason,
                },
            ],
            "weights_policy": "on_demand",
        },
    )
    response = _request(_server(), "convert.list_resample_algorithms", {}, "list")
    assert response["result"]["weights_policy"] == "on_demand"
    unavailable = next(row for row in response["result"]["algorithms"] if row["id"] == "realesrgan-anime-6b")
    assert unavailable["available"] is False
    assert unavailable["reason"] == reason


def test_a_row_without_a_reason_fails_the_contract(monkeypatch) -> None:
    monkeypatch.setattr(
        "middleware.src.services.media.subtabs.list_resample_algorithms",
        lambda: {
            "success": True,
            "algorithms": [{"id": "hat", "content": "realistic", "kind": "neural", "available": False}],
            "weights_policy": "on_demand",
        },
    )
    response = _request(_server(), "convert.list_resample_algorithms", {}, "list")
    assert "error" in response
    assert response["error"]["data"]["code"] == "app.internal"
