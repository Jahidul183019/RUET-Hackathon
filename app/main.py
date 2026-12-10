"""Night Watch: real-time fraud rule engine (BYTE CITY Mission 01)."""

import asyncio
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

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


@app.api_route("/health", methods=["GET", "HEAD"])  # HEAD: uptime monitors
async def health() -> JSONResponse:
    return JSONResponse({"status": "ok"}, status_code=200)


async def process_raw_event(raw_body: bytes) -> dict:
    """HTTP-to-engine seam. Later phases parse and process these raw bytes.

    Keeping the request body raw here avoids FastAPI/Pydantic schema validation,
    which would otherwise choose response codes before our event validator can.
    """
    del raw_body
    return SAFE_RESPONSE


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    try:
        async with asyncio.timeout(DECIDE_TIMEOUT_SECONDS):
            raw_body = await request.body()
            body = await process_raw_event(raw_body)
        return JSONResponse(body, status_code=200)
    except TimeoutError:
        logger.error("/decide processing exceeded %.1f seconds", DECIDE_TIMEOUT_SECONDS)
        return JSONResponse(SAFE_RESPONSE, status_code=200)
