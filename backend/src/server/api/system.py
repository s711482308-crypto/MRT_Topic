"""Service capability HTTP endpoint."""

from fastapi import APIRouter


def system_router(service) -> APIRouter:
    router = APIRouter(tags=["system"])

    @router.get("/api/status")
    def status():
        return service.status()

    return router
