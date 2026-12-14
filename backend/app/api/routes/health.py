"""Service health endpoint."""

from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/health", tags=["health"])
async def health_check(request: Request) -> dict[str, str]:
    """Report that the HTTP application is accepting requests."""
    return {"status": "ok", "service": request.app.title}
