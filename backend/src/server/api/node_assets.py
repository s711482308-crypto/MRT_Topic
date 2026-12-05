"""Opaque resource selection and upload for schema-declared node fields."""

from fastapi import APIRouter, File, Query, UploadFile

from ..types.node_assets import NodeAsset, NodeAssetListing
from . import NoStoreRoute


def node_asset_router(service) -> APIRouter:
    router = APIRouter(prefix="/api/node-assets", tags=["node-assets"], route_class=NoStoreRoute)

    @router.get("", response_model=NodeAssetListing)
    def list_assets(node_kind: str = Query(min_length=1, max_length=100),
                    field: list[str] = Query(min_length=1, max_length=32)):
        return service.list(node_kind, field)

    @router.post("", status_code=201, response_model=NodeAsset)
    async def upload_asset(node_kind: str = Query(min_length=1, max_length=100),
                           field: list[str] = Query(min_length=1, max_length=32), file: UploadFile = File(...)):
        return await service.upload(node_kind, field, file)

    return router
