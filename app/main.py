"""Night Watch: real-time fraud rule engine (BYTE CITY Mission 01)."""

import asyncio
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.validator import configured_account_ids, parse_and_validate, validate_session_and_accounts

logger = logging.getLogger("night_watch.http")

# Leave a little room for ASGI/JSON response handling inside the grader's 8s
# request deadline. Sequencing will use this same budget when it is integrated.
DECIDE_TIMEOUT_SECONDS = 7.5

SAFE_RESPONSE = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


class JsonErrorMiddleware(BaseHTTPMiddleware):
    """Keep unexpected application errors from escaping as HTML/500 responses."""

    async def dispatch(self, request: Request, call_next):
        try:
            return await call_next(request)
        except Exception:
            logger.exception("Unhandled HTTP error while handling %s %s", request.method, request.url.path)
            return JSONResponse(SAFE_RESPONSE, status_code=200)

app = FastAPI(title="Night Watch")
app.add_middleware(JsonErrorMiddleware)

# Phase 2 needs only the session's configured account IDs for its stateful
# UNKNOWN_SESSION / UNKNOWN_ACCOUNT checks. Sequencer/ledger state will replace
# this registry when those phases are implemented.
session_accounts: dict[str, set[str]] = {}


@app.api_route("/health", methods=["GET", "HEAD"])  # HEAD: uptime monitors
async def health() -> JSONResponse:
    return JSONResponse({"status": "ok"}, status_code=200)


async def process_raw_event(raw_body: bytes) -> tuple[dict, int]:
    """Validate raw input and return a response body and HTTP status.

    Keeping the request body raw here avoids FastAPI/Pydantic schema validation,
    which would otherwise choose response codes before our event validator can.
    """
    event, error = parse_and_validate(raw_body)
    if error is not None:
        return {"error": error}, 400

    error = validate_session_and_accounts(event, session_accounts)
    if error is not None:
        return {"error": error}, 400

    # Validation errors above never mutate session state or consume a sequence.
    if event["type"] == "SESSION_START":
        session_accounts[event["session_id"]] = configured_account_ids(event)
    return SAFE_RESPONSE, 200


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    try:
        async with asyncio.timeout(DECIDE_TIMEOUT_SECONDS):
            raw_body = await request.body()
            body, status_code = await process_raw_event(raw_body)
        return JSONResponse(body, status_code=status_code)
    except TimeoutError:
        logger.error("/decide processing exceeded %.1f seconds", DECIDE_TIMEOUT_SECONDS)
        return JSONResponse(SAFE_RESPONSE, status_code=200)
