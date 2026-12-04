"""One change-only workbench control stream, independent of media delivery."""

import asyncio

from fastapi import WebSocket, WebSocketDisconnect

from ..services.workbench_state import SNAPSHOT_INTERVAL_SECONDS, changed_state

SEND_TIMEOUT_SECONDS = 5


async def send_workbench_updates(websocket: WebSocket, state):
    await websocket.accept()
    previous = None
    request_id = None
    force_snapshot = True
    try:
        while True:
            current = await asyncio.to_thread(state.snapshot, force=force_snapshot)
            if force_snapshot:
                message = dict(type="snapshot", **current)
                if request_id is not None:
                    message["request_id"] = request_id
            else:
                changed = changed_state(previous, current)
                message = dict(type="update", **changed) if changed else None
            if message is not None:
                # Await transport backpressure instead of queuing progress. A
                # slow connection either catches up to the newest sample or
                # closes; reconnect always begins with an authoritative view.
                await asyncio.wait_for(websocket.send_json(message), SEND_TIMEOUT_SECONDS)
            previous = current
            force_snapshot, request_id = False, None
            try:
                incoming = await asyncio.wait_for(websocket.receive_json(), SNAPSHOT_INTERVAL_SECONDS)
            except asyncio.TimeoutError:
                continue
            except (ValueError, KeyError):
                await websocket.close(code=1003)
                return
            if (not isinstance(incoming, dict) or incoming.get("type") != "resync"
                    or not isinstance(incoming.get("request_id"), str)
                    or not 1 <= len(incoming["request_id"]) <= 128):
                await websocket.close(code=1008)
                return
            force_snapshot, request_id = True, incoming["request_id"]
    except WebSocketDisconnect:
        return
    except (OSError, asyncio.TimeoutError):
        try:
            await websocket.close(code=1013)
        except (RuntimeError, OSError):
            pass
