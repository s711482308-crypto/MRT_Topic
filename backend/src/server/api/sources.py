"""Source HTTP endpoints; catalog and input rules live in services."""

from fastapi import APIRouter, File, Response, UploadFile

from ..types.requests import AddCamera


def source_router(service) -> APIRouter:
    router = APIRouter(prefix="/api/sources", tags=["sources"])

    @router.get("")
    def list_sources():
        return service.sources.list()

    @router.post("", status_code=201)
    async def upload_source(file: UploadFile = File(...)):
        return await service.upload_source(file)

    @router.post("/cameras", status_code=201)
    def add_camera(payload: AddCamera):
        return service.sources.add_camera(payload.name, payload.device)

    @router.delete("/{source_id}", status_code=204)
    def delete_source(source_id: str):
        service.delete_source(source_id)
        return Response(status_code=204)

    return router
