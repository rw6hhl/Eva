import asyncio
import logging

log = logging.getLogger("eva.hub")


class Hub:
    """Реестр подключённых устройств (ESP32) и рассылка им команд из веб-панели."""

    def __init__(self):
        self._sessions = set()
        self._loop = None

    def bind_loop(self, loop):
        self._loop = loop

    def add(self, session):
        self._sessions.add(session)

    def remove(self, session):
        self._sessions.discard(session)

    def device_connected(self):
        return len(self._sessions) > 0

    def device_info(self):
        for session in list(self._sessions):
            info = getattr(session, "device_info", None)
            if info:
                return info
        return {"name": "", "fw": "", "ip": ""}

    def broadcast_json(self, obj):
        if self._loop is None or not self._sessions:
            return
        asyncio.run_coroutine_threadsafe(self._broadcast_json(obj), self._loop)

    def broadcast_image(self, image):
        if self._loop is None or not self._sessions:
            return
        asyncio.run_coroutine_threadsafe(self._broadcast_image(image), self._loop)

    def broadcast_say(self, text):
        if self._loop is None or not self._sessions:
            return False
        asyncio.run_coroutine_threadsafe(self._broadcast_say(text), self._loop)
        return True

    async def _broadcast_say(self, text):
        for session in list(self._sessions):
            try:
                await session.send_json({"type": "text", "role": "assistant", "text": text})
                await session._speak(text)
            except Exception:
                log.debug("Не удалось озвучить сообщение устройству", exc_info=True)
            finally:
                try:
                    await session._set_state("idle")
                except Exception:
                    pass

    async def _broadcast_json(self, obj):
        for session in list(self._sessions):
            try:
                await session.send_json(obj)
            except Exception:
                log.debug("Не удалось отправить команду устройству", exc_info=True)

    async def _broadcast_image(self, image):
        for session in list(self._sessions):
            try:
                await session._send_image(image)
            except Exception:
                log.debug("Не удалось отправить картинку устройству", exc_info=True)
