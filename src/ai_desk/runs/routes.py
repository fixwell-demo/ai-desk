"""GET /demo/runs: public, and read by the hub's page from a visitor's browser."""

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from ai_desk.runs.schemas import Runs
from ai_desk.runs.sources import SOURCES

logger = logging.getLogger(__name__)

RUNS_PATH = "/demo/runs"
CACHE_CONTROL = "public, max-age=30"
UNAVAILABLE = "The run log cannot be read right now."

router = APIRouter()


@router.get(RUNS_PATH, response_model=Runs)
async def demo_runs(request: Request, skill: str) -> JSONResponse:
    source = SOURCES.get(skill)
    if source is None:
        return JSONResponse({"detail": "Unknown skill"}, 404)
    try:
        runs = await source(request.app.state)
    except (SQLAlchemyError, OSError) as error:
        # The type only: database messages can quote the row and the connection.
        logger.error("Run log database access failed: %s", type(error).__name__)
        return JSONResponse({"detail": UNAVAILABLE}, 503)
    body = Runs(skill=skill, runs=runs).model_dump(mode="json")
    return JSONResponse(body, headers={"Cache-Control": CACHE_CONTROL})
