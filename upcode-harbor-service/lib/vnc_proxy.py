"""VM-specific VNC transport through the authenticated API WebSocket."""

import asyncio
import ipaddress

from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect


def ensure_proxy_running() -> bool:
    """Compatibility hook: consoles no longer start a public websockify process."""
    return True


async def relay_vnc(websocket: WebSocket, host: str, port: int) -> None:
    try:
        if not ipaddress.ip_address(host).is_loopback or not 5900 <= port <= 65535:
            raise ValueError("VNC must use a local display")
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=10)
    except (ValueError, OSError, asyncio.TimeoutError):
        await websocket.close(code=1011)
        return
    protocols = websocket.scope.get("subprotocols", [])
    await websocket.accept(subprotocol="binary" if "binary" in protocols else None)

    async def to_browser():
        while data := await reader.read(65536):
            await websocket.send_bytes(data)

    async def to_display():
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("bytes") is None:
                raise WebSocketDisconnect(code=1003)
            writer.write(message["bytes"])
            await writer.drain()

    tasks = [asyncio.create_task(to_browser()), asyncio.create_task(to_display())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.close()
        await writer.wait_closed()
        try:
            await websocket.close()
        except RuntimeError:
            pass
