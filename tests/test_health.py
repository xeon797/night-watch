"""Tests for Night Watch skeleton endpoints."""

from fastapi.testclient import TestClient

from nightwatch.app import app

client = TestClient(app)


def test_health_ok() -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_decide_malformed_json() -> None:
    resp = client.post("/decide", content=b"{not json")
    assert resp.status_code == 400
    assert resp.json() == {"error": "MALFORMED_JSON"}


def test_decide_non_object_json() -> None:
    resp = client.post("/decide", json=[1, 2, 3])
    assert resp.status_code == 400
    assert resp.json() == {"error": "MALFORMED_JSON"}


def test_decide_missing_field() -> None:
    resp = client.post("/decide", json={"session_id": "S-1", "seq": 1})
    assert resp.status_code == 400
    assert resp.json() == {"error": "MISSING_FIELD"}
