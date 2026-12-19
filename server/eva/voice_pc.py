import asyncio
import logging
import threading

import numpy as np
import sounddevice as sd

from .session import EvaSession

log = logging.getLogger("eva.voice")


class PcPlayer:
    """Проигрыватель PCM на ПК: копит чанки до tts_end и играет ответ одним непрерывным потоком.

    Чанки приходят с темповой паузой (как на ESP32), поэтому отдельное воспроизведение каждого
    чанка давало бы прерывания — здесь они склеиваются и звучат слитно.
    """

    def __init__(self, rate):
        self.rate = rate
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._stopped = False

    def feed(self, pcm):
        if not pcm:
            return
        with self._lock:
            self._buf.extend(pcm)

    def play_collected(self):
        with self._lock:
            data = bytes(self._buf)
            self._buf.clear()
            self._stopped = False
        if not data:
            return
        arr = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
        sd.play(arr, self.rate)
        sd.wait()
        sd.stop()

    def stop(self):
        with self._lock:
            self._stopped = True
            self._buf.clear()
        sd.stop()

    def play(self, pcm):
        self.feed(pcm)
        self.play_collected()


class PcVoice:
    """Режим «Компьютер»: запросы с микрофона ПК, ответы — в динамик ПК.

    Включается и выключается на лету (переключатель в панели), работает в отдельном потоке
    со своим event loop, чтобы не мешать WebSocket-серверу ESP32.
    """

    def __init__(self, core, cfg):
        self.core = core
        self.cfg = cfg
        self._thread = None
        self._loop = None
        self._stop = None
        self._session = None
        self._ready = threading.Event()
        self._error = ""
        self._lock = threading.Lock()
        self._active = False

    @property
    def active(self):
        return self._active

    def status(self):
        return {"active": self._active, "worker": self._thread is not None, "error": self._error}

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                self._active = True
                return True
            self._error = ""
            self._ready.clear()
            self._thread = threading.Thread(target=self._run, name="eva-pc-voice", daemon=True)
            self._thread.start()
        self._ready.wait(timeout=5.0)
        self._active = self._thread.is_alive() and not self._error
        if not self._active:
            log.warning("Режим «Компьютер» не запущен: %s", self._error or "микрофон/динамик недоступны")
        return self._active

    def stop(self):
        with self._lock:
            self._active = False
            loop, stop = self._loop, self._stop
        if loop is not None and stop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(stop.set)
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)
        with self._lock:
            self._thread = None
            self._loop = None
            self._stop = None
            self._session = None
        log.info("Режим «Компьютер» выключен")

    def say(self, text):
        """Озвучить фразу через динамик ПК (если режим «Компьютер» запущен)."""
        loop, session = self._loop, self._session
        if loop is None or session is None or loop.is_closed():
            return False

        async def _say():
            try:
                await session.send_json({"type": "text", "role": "assistant", "text": text})
                await session._speak(text)
            except Exception:
                log.debug("Не удалось озвучить фразу на ПК", exc_info=True)
            finally:
                try:
                    await session._set_state("idle")
                except Exception:
                    pass

        try:
            asyncio.run_coroutine_threadsafe(_say(), loop)
            return True
        except Exception:
            log.exception("Ошибка озвучки на ПК")
            return False

    def _run(self):
        try:
            asyncio.run(self._amain())
        except Exception as exc:
            self._error = str(exc)
            log.warning("Режим «Компьютер» остановлен: %s", exc)
        finally:
            self._active = False

    async def _amain(self):
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()
        self._loop = loop
        self._stop = stop
        queue = asyncio.Queue()
        player = PcPlayer(self.core.out_rate)

        async def send_json(obj):
            kind = obj.get("type")
            if kind == "state":
                log.info("состояние: %s", obj.get("state"))
            elif kind == "text":
                who = "Вы" if obj.get("role") == "user" else "Ева"
                log.info("%s: %s", who, obj.get("text"))
            elif kind == "servo":
                log.info("серво: pan=%s tilt=%s", obj.get("pan"), obj.get("tilt"))
            elif kind == "led":
                log.info("светодиод: %s", obj)
            elif kind == "stop_audio":
                await asyncio.to_thread(player.stop)
            elif kind == "tts_start":
                with player._lock:
                    player._buf.clear()
            elif kind == "tts_end":
                await asyncio.to_thread(player.play_collected)

        async def send_audio(pcm):
            player.feed(pcm)

        session = EvaSession(
            self.core, send_json, send_audio,
            wake_required=bool(self.cfg.get("wake_required_for_pc", False)),
            name="pc", mode="pc",
        )
        self._session = session
        await session.start()

        def cb(indata, frames, time_info, status):
            if loop.is_closed():
                return
            try:
                loop.call_soon_threadsafe(queue.put_nowait, bytes(indata))
            except Exception:
                pass

        stream = None
        try:
            stream = sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=512, callback=cb)
            stream.start()
        except Exception as exc:
            self._error = "нет доступа к микрофону/динамику: %s" % exc
            await session.close()
            self._ready.set()
            return
        log.info("Голосовой режим «Компьютер» запущен. Говорите в микрофон%s.",
                 " (сначала слово «%s»)" % (self.core.wake_word,) if session.wake_required else "")
        self._ready.set()

        async def pump():
            while not stop.is_set():
                data = await queue.get()
                await session.feed_audio(data)

        tasks = [asyncio.create_task(pump()), asyncio.create_task(stop.wait())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
            await session.close()


async def run_voice_pc(core, cfg):
    """Совместимость с --mode voice: запускает режим «Компьютер» и ждёт его остановки."""
    pc = PcVoice(core, cfg)
    if not await asyncio.to_thread(pc.start):
        log.warning("Голосовой режим ПК не запущен: %s", pc.status().get("error"))
        return
    try:
        while pc.active:
            await asyncio.sleep(0.2)
    finally:
        await asyncio.to_thread(pc.stop)
