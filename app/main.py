"""Night Watch: real-time fraud rule engine (BYTE CITY Mission 01)."""

from fastapi import FastAPI
from fastapi.responses import JSONResponse

app = FastAPI(title="Night Watch")


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse({"status": "ok"}, status_code=200)
