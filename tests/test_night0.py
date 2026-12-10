"""End-to-end Night 0 replay test through the ASGI app."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from nightwatch.app import app
from tools.replay import replay_night


@pytest.mark.anyio
async def test_night0_full_replay() -> None:
    transport = httpx.ASGITransport(app=app)
    passed, total, lines = await replay_night(
        Path("tests/data/Night_Watch_Night_0.json"),
        base_url="http://test",
        session_suffix="pytest-night0",
        transport=transport,
    )
    assert passed == total, "\n".join(lines)
    assert total > 0

    # Also verify seq 6 specifics directly via ASGI client
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Duplicate of seq 6 with same suffix should replay exact HOLD response
        import json

        night0 = json.loads(Path("tests/data/Night_Watch_Night_0.json").read_text(encoding="utf-8"))
        ev6 = dict(night0["deliveries"][5]["event"])
        ev6["session_id"] = f"{ev6['session_id']}-pytest-night0"
        resp = await client.post("/decide", json=ev6)
        assert resp.status_code == 200
        body = resp.json()
        assert body["decision"] == "HOLD"
        assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
        assert body["matched_rules"] == ["R-ATO-03"]
        assert body["balance_after"] == 65000
        assert body["facts"] == {
            "f.mins_since_sim_swap": 15,
            "counterparty.is_new": True,
            "f.out_count_10m": 0,
            "f.failed_logins_45m": 2,
        }
