"""Batch analysis control and media signaling."""

from fastapi import APIRouter

from ..media.types import MediaOffer
from ..types.requests import StartAnalysisBatch
from . import NoStoreRoute


def run_router(service, peers) -> APIRouter:
    router = APIRouter(prefix="/api/runs", tags=["runs"], route_class=NoStoreRoute)

    @router.get("/batch/current")
    def current_batch():
        return service.current_batch()

    @router.post("/batch", status_code=201)
    def start_batch(payload: StartAnalysisBatch):
        return service.start_batch(payload.source_ids, payload.confidence, payload.frame_stride)

    @router.post("/batch/stop")
    def stop_batch():
        return service.runs.stop_batch()

    @router.post("/{run_id}/offer")
    async def media_offer(run_id: str, payload: MediaOffer):
        return await peers.answer(run_id, payload.sdp, payload.type)

    return router
