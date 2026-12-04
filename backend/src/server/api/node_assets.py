"""Opaque resource selection and upload for schema-declared node fields."""

from fastapi import APIRouter, File, Query, Response, UploadFile

from ..types.node_assets import NodeAsset, NodeAssetListing


def node_asset_router(service) -> APIRouter:
    router = APIRouter(prefix="/api/node-assets", tags=["node-assets"])

    @router.get("", response_model=NodeAssetListing)
    def list_assets(response: Response, node_kind: str = Query(min_length=1, max_length=100),
                    field: list[str] = Query(min_length=1, max_length=32)):
        response.headers["Cache-Control"] = "no-store"
        return service.list(node_kind, field)

    @router.post("", status_code=201, response_model=NodeAsset)
    async def upload_asset(response: Response, node_kind: str = Query(min_length=1, max_length=100),
                           field: list[str] = Query(min_length=1, max_length=32), file: UploadFile = File(...)):
        response.headers["Cache-Control"] = "no-store"
        return await service.upload(node_kind, field, file)

    return router
