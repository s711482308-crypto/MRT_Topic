"""Configured provider graph editing endpoints."""

from fastapi import APIRouter

from ..types.requests import ReplacePipeline
from . import NoStoreRoute


def pipeline_router(service) -> APIRouter:
    router = APIRouter(prefix="/api/pipeline", tags=["pipeline"], route_class=NoStoreRoute)

    @router.get("")
    @router.post("/reload", name="reload_nodes")
    def pipeline_configuration():
        return service.pipeline_configuration()

    @router.put("")
    def replace_pipeline(payload: ReplacePipeline):
        return service.replace_pipeline(payload.configuration, payload.revision)

    return router
