"""Combined API router registering all endpoint groups under /api."""

from fastapi import APIRouter

from app.api.routes.health import router as health_router
from app.api.routes.leads import router as leads_router
from app.api.routes.pipeline import router as pipeline_router

api_router = APIRouter(prefix="/api")
api_router.include_router(health_router)
api_router.include_router(leads_router)
api_router.include_router(pipeline_router)

__all__ = ["api_router"]
