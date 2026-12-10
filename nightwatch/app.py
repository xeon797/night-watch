"""FastAPI application for Night Watch (PS §5)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="Night Watch", version="0.1.0")


@app.get("/health")
async def health() -> dict[str, str]:
    """Health check endpoint (PS §5)."""
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    """Skeleton decision endpoint; validates JSON object (PS §5, §8.4)."""
    raw_bytes = await request.body()
    try:
        payload: Any = json.loads(raw_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    return JSONResponse(
        status_code=200,
        content={
            "decision": "ACK",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
        },
    )
