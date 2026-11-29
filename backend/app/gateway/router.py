from fastapi import APIRouter, Request, Response

router = APIRouter(tags=["gateway"])


@router.api_route(
    "/gateway/{service_slug}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False
)
async def gateway(request: Request, service_slug: str, path: str) -> Response:
    # The path parameters are decoded by the framework and are deliberately not used: the pipeline validates
    # the original raw path from the ASGI scope.
    return await request.app.state.gateway.handle(request)
