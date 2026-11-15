"""Analysis control, signaling and pushed result endpoints."""

from fastapi import APIRouter, WebSocket
from fastapi.routing import APIRoute

from ..media.types import MediaOffer
from ..media.updates import send_updates
from ..types.requests import StartRun


class _LiveResultRoute(APIRoute):
    """Result responses are transient views and must not enter browser caches."""

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def live_response(request):
            response = await handle(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        return live_response


def run_router(service, peers) -> APIRouter:
    router = APIRouter(prefix="/api/runs", tags=["runs"], route_class=_LiveResultRoute)

    @router.get("/current")
    def current_run():
        return service.current_run()

    @router.post("", status_code=201)
    def start_run(payload: StartRun):
        return service.start_run(payload.source_id, payload.confidence, payload.frame_stride)

    @router.get("/{run_id}")
    def run_status(run_id: str):
        return service.runs.get(run_id).snapshot()

    @router.post("/{run_id}/stop")
    def stop_run(run_id: str):
        return service.runs.stop(run_id).snapshot()

    @router.post("/{run_id}/offer")
    async def media_offer(run_id: str, payload: MediaOffer):
        return await peers.answer(run_id, payload.sdp, payload.type)

    @router.websocket("/{run_id}/updates")
    async def updates(websocket: WebSocket, run_id: str):
        await send_updates(websocket, service.runs, run_id)

    return router
