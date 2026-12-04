"""Push analysis snapshots without sending image data or retaining history."""

import asyncio

from fastapi import WebSocket, WebSocketDisconnect

from ..core.errors import ServiceError
from ..types.runs import TERMINAL_STATES

SNAPSHOT_INTERVAL_SECONDS = 0.2


async def send_updates(websocket: WebSocket, runs, run_id: str):
    try:
        run = runs.get(run_id)
    except ServiceError:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    previous = None
    next_snapshot = 0.0
    try:
        while True:
            try:
                if runs.get(run_id) is not run:
                    break
            except ServiceError:
                break
            snapshot = run.snapshot()
            signature = (snapshot.get("processed_frames"), snapshot["state"],
                         snapshot.get("playback_ready"), snapshot.get("total_frames"),
                         snapshot.get("playback_cancelled"),
                         snapshot.get("playback_pacing"), snapshot.get("playback_rate"),
                         tuple(sorted(snapshot.get("input", {}).items())))
            now = asyncio.get_running_loop().time()
            state_changed = previous is None or signature[1] != previous[1]
            if signature != previous and (state_changed or now >= next_snapshot):
                await websocket.send_json(snapshot)
                previous = signature
                next_snapshot = now + SNAPSHOT_INTERVAL_SECONDS
            if snapshot["state"] in TERMINAL_STATES:
                break
            # Receive as well as send: a quiet analysis must still notice a departed viewer.
            try:
                message = await asyncio.wait_for(websocket.receive(), timeout=0.05)
                if message["type"] == "websocket.disconnect":
                    return
            except asyncio.TimeoutError:
                pass
    except (WebSocketDisconnect, OSError):
        return
    await websocket.close(code=1000)
