"""Service capability HTTP endpoint."""

from fastapi import APIRouter, WebSocket

from ..services.workbench_state import WorkbenchState
from .updates import send_workbench_updates


def system_router(service) -> APIRouter:
    router = APIRouter(tags=["system"])
    state = WorkbenchState(service)

    @router.get("/api/status")
    def status():
        return service.status()

    @router.websocket("/api/updates")
    async def workbench_updates(websocket: WebSocket):
        await send_workbench_updates(websocket, state)

    return router
