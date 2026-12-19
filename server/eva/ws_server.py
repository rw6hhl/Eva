import asyncio
import json
import logging

import websockets
from websockets.asyncio.server import serve

from . import __version__
from .session import EvaSession

log = logging.getLogger("eva.ws")


def make_ws_handler(core, cfg, hub=None):
    async def handler(ws):
        session = None

        async def send_json(obj):
            await ws.send(json.dumps(obj, ensure_ascii=False))

        async def send_audio(data):
            await ws.send(data)

        try:
            await send_json({
                "type": "hello",
                "server": "eva",
                "version": __version__,
                "rate_in": core.in_rate,
                "rate_out": core.out_rate,
            })
            session = EvaSession(
                core, send_json, send_audio,
                wake_required=bool(cfg.get("wake_required_for_device", True)),
                name="ws",
            )
            await session.start()
            await send_json({"type": "volume", "percent": core.gain_percent})
            if hub is not None:
                hub.add(session)
            log.info("Клиент подключён: %s", getattr(ws, "remote_address", "?"))
            async for msg in ws:
                if isinstance(msg, (bytes, bytearray)):
                    await session.feed_audio(bytes(msg))
                    continue
                try:
                    obj = json.loads(msg)
                except ValueError:
                    continue
                kind = obj.get("type")
                if kind == "hello":
                    session.device_info = {
                        "name": str(obj.get("device", obj.get("name", "ESP32"))),
                        "fw": str(obj.get("fw", "")),
                        "ip": str(getattr(ws, "remote_address", ("", 0))[0]),
                    }
                    core.fw_version = session.device_info["fw"]
                    await send_json({"type": "hello_ok", "rate_in": core.in_rate, "rate_out": core.out_rate})
                elif kind == "ping":
                    await send_json({"type": "pong"})
                elif kind == "text":
                    await session.handle_text(str(obj.get("text", "")))
                elif kind == "reset":
                    session.vad.reset()
                    await send_json({"type": "reset_ok"})
        except websockets.ConnectionClosed:
            pass
        finally:
            if session is not None:
                if hub is not None:
                    hub.remove(session)
                await session.close()
            log.info("Клиент отключён")

    return handler


async def serve_forever(core, cfg, hub=None):
    handler = make_ws_handler(core, cfg, hub)
    host = cfg["server"].get("host", "0.0.0.0")
    port = int(cfg["server"].get("port", 8765))
    async with serve(handler, host, port, max_size=None):
        log.info("WebSocket-сервер слушает ws://%s:%s", host, port)
        await asyncio.Future()
