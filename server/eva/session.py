import asyncio
import logging
import time

import numpy as np

from .vad import SpeechSegmenter

log = logging.getLogger("eva.session")


class EvaSession:
    """Один клиент: приём PCM 16 кГц, VAD, распознавание, ответ, отправка TTS-PCM."""

    def __init__(self, core, send_json, send_audio, wake_required=True, name="device", mode="esp32"):
        self.core = core
        self.send_json = send_json
        self.send_audio = send_audio
        self.wake_required = bool(wake_required)
        self.name = name
        self.mode = mode
        self.device_info = None
        self.vad = SpeechSegmenter()
        self.state = "idle"
        self._queue = asyncio.Queue()
        self._worker = None
        self._closed = False
        self._text_lock = asyncio.Lock()
        self._awake_until = 0.0
        self._memo_step = 0
        self._memo_q = ""

    async def start(self):
        self._worker = asyncio.create_task(self._run())
        await self._set_state("idle")

    async def close(self):
        self._closed = True
        if self._worker:
            self._worker.cancel()

    async def _set_state(self, state):
        self.state = state
        await self.send_json({"type": "state", "state": state})

    async def feed_audio(self, pcm_bytes):
        if self._closed or self.state not in ("idle", "listening"):
            return
        if self.mode != getattr(self.core, "voice_mode", "esp32"):
            if self.state != "idle":
                await self._set_state("idle")
            return
        if len(pcm_bytes) % 2:
            pcm_bytes = pcm_bytes[:-1]
        if not pcm_bytes:
            return
        audio = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32) / 32768.0
        events = await asyncio.to_thread(self.vad.feed, audio)
        for kind, payload in events:
            if kind == "start":
                if self.state == "idle":
                    await self._set_state("listening")
            elif kind == "end":
                await self._queue.put(payload)

    async def handle_text(self, text, wake_required=None):
        async with self._text_lock:
            await self._process_text(text, self.wake_required if wake_required is None else wake_required)

    async def _run(self):
        while True:
            audio = await self._queue.get()
            try:
                await self._handle_audio(audio)
            except Exception:
                log.exception("Ошибка обработки фразы")
                await self._set_state("idle")

    async def _handle_audio(self, audio):
        await self._set_state("thinking")
        text = await asyncio.to_thread(self.core.transcribe, audio, 16000)
        log.info("[%s] распознано: %r", self.name, text)
        if not text:
            await self._set_state("idle")
            return
        await self.send_json({"type": "text", "role": "user", "text": text})

        if self.core.enrolling():
            await self._handle_enroll(text, audio)
            return

        who = await asyncio.to_thread(self.core.identify_speaker, audio, 16000)
        if who:
            log.info("[%s] голос узнан: %s", self.name, who)

        if self._memo_step:
            await self._handle_memo(text)
            return

        memo = self.core.parse_memorize(text)
        if memo and not self.wake_required:
            await self._start_memo(memo)
            return

        if not self.wake_required:
            await self._run_command(text, raw_text=text, wake_required=False)
            return

        has_wake, rest = self.core.split_wake(text)
        awaiting = time.monotonic() < self._awake_until
        self._awake_until = 0.0
        if not has_wake and not awaiting:
            await self._set_state("idle")
            return
        if not has_wake:
            rest = text
        rest = rest.strip(" ,.!?\u2014-\t\n")

        if has_wake and self.core.ack_wake:
            await self.send_json({"type": "text", "role": "assistant", "text": self.core.ack_wake})
            await self._speak(self.core.ack_wake)

        if not rest:
            self._awake_until = time.monotonic() + self.core.followup_seconds
            await self._set_state("idle")
            return

        memo = self.core.parse_memorize(rest)
        if memo:
            await self._start_memo(memo)
            return

        if self.core.ack_command and not self.core.is_switch_phrase(rest):
            await self.send_json({"type": "text", "role": "assistant", "text": self.core.ack_command})
            await self._speak(self.core.ack_command)

        await self._run_command(rest, raw_text=text, wake_required=False)

    async def _start_memo(self, memo):
        self._memo_step = 1
        self._memo_q = ""
        reply = "Слушаю и запоминаю." if memo == "запомни" else "Слушаю и записываю."
        await self.send_json({"type": "text", "role": "assistant", "text": reply})
        await self._speak(reply)
        await self._set_state("idle")

    async def _handle_memo(self, text):
        text = (text or "").strip(" ,.!?\u2014-\t\n")
        if self._memo_step == 1:
            self._memo_q = text
            self._memo_step = 2
            reply = "Записала вопрос. Теперь скажите ответ."
            await self.send_json({"type": "text", "role": "assistant", "text": reply})
            await self._speak(reply)
            await self._set_state("idle")
            return
        question = self._memo_q
        answer = text
        self._memo_step = 0
        self._memo_q = ""
        ok, msg = await asyncio.to_thread(self.core.save_answer, question, answer)
        if ok:
            reply = "Запомнила. На вопрос «%s» отвечаю: «%s»." % (question, answer)
        else:
            reply = "Не получилось запомнить: %s." % (msg or "ошибка")
        await self.send_json({"type": "text", "role": "assistant", "text": reply})
        await self._speak(reply)
        await self._set_state("idle")

    async def _handle_enroll(self, text, audio):
        name = self.core.extract_name(text)
        if not name:
            self.core.enroll_start(30)
            reply = "Не расслышала имя. Повторите, пожалуйста, как вас зовут?"
            await self.send_json({"type": "text", "role": "assistant", "text": reply})
            await self._speak(reply)
            await self._set_state("idle")
            return
        ok, reply = await asyncio.to_thread(self.core.enroll_person, name, audio, 16000)
        await self.send_json({"type": "text", "role": "assistant", "text": reply})
        await self._speak(reply)
        await self._set_state("idle")

    async def _run_command(self, text, raw_text, wake_required):
        await self._set_state("thinking")
        result = await asyncio.to_thread(self.core.process_text, text, wake_required, "ESP32", raw_text)
        await self._finish_turn(result)

    async def _process_text(self, text, wake_required):
        await self._set_state("thinking")
        await self.send_json({"type": "text", "role": "user", "text": text})
        result = await asyncio.to_thread(self.core.process_text, text, wake_required, "ESP32")
        await self._finish_turn(result)

    async def _finish_turn(self, result):
        if result.get("ignored"):
            await self._set_state("idle")
            return
        reply = result.get("reply") or ""
        if reply:
            await self.send_json({"type": "text", "role": "assistant", "text": reply})
        for action in result.get("actions", []):
            await self.send_json(action)
        image = result.get("image")
        if image:
            await self._send_image(image)
        if reply:
            await self._speak(reply)
        await self._set_state("idle")

    async def _send_image(self, image):
        raw = image.get("rgb565") or b""
        if not raw:
            return
        await self.send_json({"type": "image_start", "w": image.get("w", 128), "h": image.get("h", 160), "format": "rgb565be"})
        chunk = 8192
        for i in range(0, len(raw), chunk):
            await self.send_audio(raw[i:i + chunk])
            await asyncio.sleep(0)
        await self.send_json({"type": "image_end"})

    async def _speak(self, text):
        pcm = await asyncio.to_thread(self.core.synthesize_for_device, text)
        if pcm is None or len(pcm) == 0:
            return
        await self._set_state("speaking")
        await self.send_json({"type": "tts_start", "rate": self.core.out_rate, "channels": 1})
        raw = memoryview(pcm).cast("B")
        chunk = 8192
        rate = max(1, int(self.core.out_rate))
        for i in range(0, len(raw), chunk):
            part = bytes(raw[i:i + chunk])
            await self.send_audio(part)
            # темповая отправка: чуть быстрее реального времени, чтобы буфер платы не переполнялся;
            # для режима «Компьютер» чанки играются целиком после tts_end — пауза не нужна
            if self.mode != "pc":
                await asyncio.sleep((len(part) / 2.0 / rate) * 0.95)
        await self.send_json({"type": "tts_end"})
