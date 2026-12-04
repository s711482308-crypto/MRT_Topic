"""Composition root: wire services, HTTP routes and static workbench assets."""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .api.node_assets import node_asset_router
from .api.pipeline import pipeline_router
from .api.runs import run_router
from .api.sources import source_router
from .api.system import system_router
from .core.config import Settings
from .core.errors import ServiceError
from .media.peers import PeerManager
from .services.node_assets import NodeAssetService
from .services.workbench import WorkbenchService


def create_app(settings: Settings, analyzer_factory=None) -> FastAPI:
    service = WorkbenchService(settings, analyzer_factory)
    peers = PeerManager(service.runs)
    node_assets = NodeAssetService(settings, registry_factory=lambda: service.pipeline.registry())

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            try:
                await peers.close()
            finally:
                await asyncio.to_thread(service.close)

    app = FastAPI(title="MRT Server", version="0.1.0", lifespan=lifespan)
    app.state.service = service
    app.state.sources = service.sources
    app.state.runs = service.runs
    app.state.peers = peers
    app.state.node_assets = node_assets

    @app.exception_handler(ServiceError)
    async def domain_error(request, exc):
        return JSONResponse(status_code=exc.status, content={"detail": {"code": exc.code, "detail": exc.detail}})

    app.include_router(system_router(service))
    app.include_router(node_asset_router(node_assets))
    app.include_router(pipeline_router(service))
    app.include_router(source_router(service))
    app.include_router(run_router(service, peers))

    ui_assets = settings.root / "assets" / "frontend"
    if ui_assets.is_dir():
        app.mount("/assets/frontend", StaticFiles(directory=ui_assets), name="ui-assets")

    @app.get("/", include_in_schema=False)
    def workbench():
        index = ui_assets / "dist" / "index.html"
        if not index.is_file():
            raise HTTPException(status_code=503, detail={"code": "frontend_not_built"})
        return FileResponse(index)

    return app


