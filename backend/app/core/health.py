"""Health endpoints. Responses carry no configuration, versions or exception details."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.core.database import check_database
from app.core.errors import error_response

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def live() -> dict[str, str]:
    return {"status": "live"}


@router.get("/ready")
async def ready(request: Request) -> JSONResponse:
    if await check_database(request.app.state.engine):
        return JSONResponse({"status": "ready"})
    return error_response(request.state.request_id, 503, "dependency_unavailable")
