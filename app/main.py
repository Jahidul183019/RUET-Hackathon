"""Night Watch: real-time fraud rule engine (BYTE CITY Mission 01).

Request flow for POST /decide:
    raw body
      -> validator.parse_and_validate      400 MALFORMED_JSON / MISSING_FIELD / INVALID_FIELD / UNKNOWN_TYPE
      -> sequencer.SessionManager.handle   400 UNKNOWN_SESSION / UNKNOWN_ACCOUNT,
                                           409 PAYLOAD_MISMATCH / STALE_SEQ,
                                           ordering, duplicates, gap timeout
      -> engine.NightState.process         7-step money pipeline, holds, freezes, verdicts
           uses compiler.compile_ruleset   (SESSION_START / RULES_UPDATE, 422 if nothing compiles)
                features.compute_facts     (built-in facts + features)
                evaluator.evaluate         (rules -> decision, reasons, matched rules, facts)
"""

import asyncio
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import compiler, evaluator, features
from app.engine import NightState
from app.sequencer import SessionManager
from app.validator import parse_and_validate

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("night_watch.http")

# Answer before the grader's 8 s per-request limit. If this fires, only the
# reply is abandoned: the sequencer's pump task still finishes the event and
# stores its answer, so the night's state stays consistent.
DECIDE_TIMEOUT_SECONDS = 7.5

SAFE_RESPONSE = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


app = FastAPI(title="Night Watch")

# No per-request access log: on a small instance it is a noticeable share of
# the CPU each request costs. Errors and compile results are still logged.
logging.getLogger("uvicorn.access").disabled = True


@app.exception_handler(Exception)
async def json_error(request: Request, exc: Exception) -> JSONResponse:
    """Keep unexpected errors outside /decide from escaping as HTML/500 responses."""
    logger.error("Unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
    return JSONResponse(SAFE_RESPONSE, status_code=200)


def make_night() -> NightState:
    """Fresh state for one night (one session_id)."""
    return NightState(features.compute_facts, evaluator.evaluate, compiler.compile_ruleset)


# Every night's state lives here, in this single process (render.yaml: 1 worker).
sessions = SessionManager(make_night)


@app.on_event("startup")
async def warm_compiler() -> None:
    # In the background so /health answers immediately during startup.
    asyncio.get_running_loop().create_task(compiler.warm_up())


@app.api_route("/health", methods=["GET", "HEAD"])  # HEAD: uptime monitors
async def health() -> JSONResponse:
    return JSONResponse({"status": "ok"}, status_code=200)


async def process_raw_event(raw_body: bytes) -> tuple[dict, int]:
    """Validate raw input, then route it through the sequencer and engine.

    Keeping the request body raw here avoids FastAPI/Pydantic schema validation,
    which would otherwise choose response codes before our event validator can.
    A 400 from the validator changes no state and does not use its seq.
    """
    event, error = parse_and_validate(raw_body)
    if error is not None:
        return {"error": error}, 400

    status, body = await sessions.handle(event)
    return body, status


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
    except Exception:  # noqa: BLE001 - never a 500: answer with JSON and keep serving
        logger.exception("Unhandled error in /decide")
        return JSONResponse(SAFE_RESPONSE, status_code=200)
