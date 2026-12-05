"""HTTP request validation and response transport."""

from fastapi.routing import APIRoute


class NoStoreRoute(APIRoute):
    """Prevent caching API responses that reflect mutable workbench state."""

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def live_response(request):
            response = await handle(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        return live_response
