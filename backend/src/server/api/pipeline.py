"""Configured provider graph editing endpoints."""

from fastapi import APIRouter, Response

from ..types.requests import ReplacePipeline


def pipeline_router(service) -> APIRouter:
    router = APIRouter(prefix="/api/pipeline", tags=["pipeline"])

    @router.get("")
    def pipeline_configuration(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return service.pipeline_configuration()

    @router.put("")
    def replace_pipeline(payload: ReplacePipeline, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return service.replace_pipeline(payload.configuration, payload.revision)

    @router.post("/reload")
    def reload_nodes(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return service.pipeline_configuration()

    return router
