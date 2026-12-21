import asyncio
import logging
import re
import time

import numpy as np

from .modes import SoundEventDetector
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
        self.detector = SoundEventDetector(trainer=getattr(core, "cough_train", None))
        self.state = "idle"
        self._queue = asyncio.Queue()
        self._worker = None
        self._closed = False
        self._text_lock = asyncio.Lock()
        self._awake_until = 0.0
        self._memo_step = 0
        self._memo_q = ""
        self._barge_buf = np.zeros(0, dtype=np.float32)
        self._barge_last = 0.0
        self._barge_busy = False
        self._barge_stop = False
        self._speak_started = 0.0
        self._mute_until = 0.0

    _STOP_RE = re.compile(r"^(?:стоп|хватит|достаточно|замолчи|заткнись|перестань|прекрати|тишина|тихо|отмена|не\s+надо)(?:\s+(?:ева|пожалуйста))*$")

    @property
    def source_label(self):
        return "Компьютер" if self.mode == "pc" else "ESP32"

    async def start(self):
        self._worker = asyncio.create_task(self._run())
        await self._set_state("idle")

    async def close(self):
        self._closed = True
        if self._worker:
            self._worker.cancel()

    async def _set_state(self, state):
        self.state = state
        if state == "speaking":
            self._speak_started = time.monotonic()
            self._barge_buf = np.zeros(0, dtype=np.float32)
            self._barge_last = 0.0
        await self.send_json({"type": "state", "state": state})

    async def _feed_stop_check(self, audio):
        """Во время озвучки слушает микрофон: слово «стоп»/«хватит»/«замолчи» прерывает ответ."""
        if self._barge_busy:
            return
        if self._speak_started and time.monotonic() - self._speak_started < 0.6:
            return
        self._barge_buf = np.concatenate([self._barge_buf, audio]) if self._barge_buf.size else audio.copy()
        max_len = int(16000 * 2.0)
        if self._barge_buf.size > max_len:
            self._barge_buf = self._barge_buf[-max_len:]
        if self._barge_buf.size < int(16000 * 0.6):
            return
        now = time.monotonic()
        if now - self._barge_last < 0.55:
            return
        self._barge_last = now
        self._barge_busy = True
        try:
            chunk = self._barge_buf[-int(16000 * 1.8):]
            text = await asyncio.to_thread(self.core.transcribe, chunk, 16000)
            norm = re.sub(r"[^а-яa-z\s]", " ", (text or "").lower().replace("ё", "е"))
            norm = re.sub(r"\s+", " ", norm).strip()
            if norm and self._STOP_RE.match(norm):
                self._barge_stop = True
                self._barge_buf = np.zeros(0, dtype=np.float32)
                log.info("[%s] стоп-слово во время ответа: %r", self.name, text)
                try:
                    await self.send_json({"type": "stop_audio"})
                except Exception:
                    log.debug("Не удалось остановить озвучку", exc_info=True)
        except Exception:
            log.debug("Ошибка распознавания стоп-слова", exc_info=True)
        finally:
            self._barge_busy = False

    async def feed_audio(self, pcm_bytes):
        if self._closed:
            return
        if time.monotonic() < self._mute_until:
            # хвост своей озвучки из динамика ещё звучит в микрофон (в т. ч. во время записи голоса)
            self.vad.reset()
            return
        if self.state == "speaking":
            if getattr(self.core, "cough_training", False):
                return
            if len(pcm_bytes) % 2:
                pcm_bytes = pcm_bytes[:-1]
            if not pcm_bytes:
                return
            audio = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32) / 32768.0
            await self._feed_stop_check(audio)
            return
        if self.state not in ("idle", "listening"):
            return
        if getattr(self.core, "cough_training", False):
            self.vad.reset()
            self.detector.reset()
            if self.state != "idle":
                await self._set_state("idle")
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
        if self.core.mode_enabled("politeness"):
            for kind in self.detector.feed(audio):
                log.info("[%s] звуковое событие: %s", self.name, kind)
                if self.state == "listening":
                    self.vad.reset()
                    await self._set_state("idle")
                await self._queue.put(("event", kind))
        else:
            self.detector.reset()
        events = await asyncio.to_thread(self.vad.feed, audio)
        for kind, payload in events:
            if kind == "start":
                if self.state == "idle":
                    await self._set_state("listening")
            elif kind == "end":
                await self._queue.put(payload)

    async def handle_text(self, text, wake_required=None):
        async with self._text_lock:
            if self.core.voice_picking():
                await self._process_text(text, False)
                return
            await self._process_text(text, self.wake_required if wake_required is None else wake_required)

    async def _run(self):
        while True:
            item = await self._queue.get()
            try:
                if isinstance(item, tuple) and item and item[0] == "event":
                    await self._handle_sound_event(item[1])
                else:
                    await self._handle_audio(item)
            except Exception:
                log.exception("Ошибка обработки фразы")
                await self._set_state("idle")

    async def _handle_sound_event(self, kind):
        if self.core.mode_enabled("silent"):
            return
        if self.state != "idle":
            await self._set_state("idle")
        reply = await asyncio.to_thread(self.core.sound_event_reply, kind, self.source_label)
        if not reply:
            return
        await self._set_state("thinking")
        await self.send_json({"type": "text", "role": "assistant", "text": reply})
        await self._speak(reply)
        await self._set_state("idle")

    async def _handle_audio(self, audio):
        await self._set_state("thinking")
        text = await asyncio.to_thread(self.core.transcribe, audio, 16000)
        log.info("[%s] распознано: %r", self.name, text)
        if not text:
            await self._set_state("idle")
            return
        await self.send_json({"type": "text", "role": "user", "text": text})

        if self.core.mode_enabled("silent"):
            await asyncio.to_thread(self.core.note_silent, text, self.source_label)
            await self._set_state("idle")
            return

        if self.core.is_stop(text):
            log.info("[%s] стоп-команда: %r", self.name, text)
            await self._set_state("idle")
            return

        if self.core.enrolling():
            # во время знакомства и записи голоса произносимого имени (без слова «Ева»)
            await self._handle_enroll(text, audio)
            return

        if self.core.voice_picking():
            await self._run_command(text, raw_text=text, wake_required=False)
            return

        cur_before = self.core.current_person_name()
        who = await asyncio.to_thread(self.core.identify_speaker, audio, 16000)
        if who:
            log.info("[%s] голос узнан: %s", self.name, who)
        allowed, reason = self.core.speaker_allowed(who, cur_before)
        if not allowed:
            if cur_before != self.core.current_person_name():
                self.core.restore_current(cur_before)
            log.info("[%s] голос не допущен (%s): %r", self.name, reason, text)
            await asyncio.to_thread(self.core.note_voice_rejected, text, who, reason, self.source_label)
            await self._set_state("idle")
            return

        kind = await asyncio.to_thread(self.core.polite_sound_text_event, text)
        if kind:
            reply = await asyncio.to_thread(self.core.sound_event_reply, kind, self.source_label)
            if reply:
                await self.send_json({"type": "text", "role": "assistant", "text": reply})
                await self._speak(reply)
                await self._set_state("idle")
                return

        if self._memo_step:
            await self._handle_memo(text)
            return

        filter_active = bool(self.core.voice_filter_state().get("active"))
        has_wake, rest = self.core.split_wake(text)
        awaiting = time.monotonic() < self._awake_until
        if not has_wake and not awaiting:
            if self.core.filter_requires_wake():
                # фильтр включён, но голос текущего не записан: без слова «Ева» не отвечаем (ТВ, разговоры)
                log.debug("[%s] без слова пробуждения (голос не записан): %r", self.name, text)
                await asyncio.to_thread(self.core.note_wake_missing, text, self.source_label, "голос текущего не записан")
                await self._set_state("idle")
                return
            if not self.wake_required and not (self.mode == "pc" and filter_active):
                memo = self.core.parse_memorize(text)
                if memo:
                    # фразу-команду «запомни»/«запиши» при разговоре без слова пробуждения не записываем в словарь
                    await self._set_state("idle")
                    return
                await self._run_command(text, raw_text=text, wake_required=False)
                return
            if self.mode == "pc" and filter_active:
                # голосовой фильтр включён: без обращения «Ева» команды не выполняем (защита от телевизора)
                log.info("[%s] пропущено без слова «Ева»: %r", self.name, text)
                await asyncio.to_thread(self.core.note_wake_missing, text, self.source_label, "фильтр голоса включён")
            await self._set_state("idle")
            return

        self._awake_until = 0.0
        if not has_wake:
            rest = text
        rest = rest.strip(" ,.!?\u2014-\t\n")

        if not rest:
            # назвали просто «Ева» — отвечаем короткой фразой отклика и слушаем продолжение
            self._awake_until = time.monotonic() + self.core.followup_seconds
            await self._run_command(text, raw_text=text, wake_required=False)
            return

        memo = self.core.parse_memorize(rest)
        if memo:
            await self._start_memo(memo)
            return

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
        if getattr(self.core, "_enroll_for", "") == "current":
            ok, reply = await asyncio.to_thread(self.core.enroll_current_voice, audio, 16000, text)
            await self.send_json({"type": "text", "role": "assistant", "text": reply})
            await self._speak(reply)
            await self._set_state("idle")
            return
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
        result = await asyncio.to_thread(self.core.process_text, text, wake_required, self.source_label, raw_text)
        await self._finish_turn(result)

    async def _process_text(self, text, wake_required):
        await self._set_state("thinking")
        await self.send_json({"type": "text", "role": "user", "text": text})
        result = await asyncio.to_thread(self.core.process_text, text, wake_required, self.source_label)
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
        if reply and result.get("voice_applied"):
            await self._speak_new_voice(reply)
        elif reply:
            await self._speak(reply, prefix=result.get("voice_prefix") or "",
                              pause_s=float(result.get("voice_pause_s") or 0.0))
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

    async def _speak_new_voice(self, text):
        """Озвучивает фразу новым голосом: без старого префикса «Ева,» и после смены голоса в TTS."""
        self._barge_stop = False
        try:
            await asyncio.sleep(0.15)
            pcm = await asyncio.to_thread(self.core.synthesize_for_device, text)
        except Exception:
            log.exception("Не удалось синтезировать фразу новым голосом")
            return
        if pcm is None or len(pcm) == 0:
            return
        await self._set_state("speaking")
        await self.send_json({"type": "tts_start", "rate": self.core.out_rate, "channels": 1})
        raw = memoryview(pcm).cast("B")
        chunk = 8192
        rate = max(1, int(self.core.out_rate))
        for i in range(0, len(raw), chunk):
            if self._barge_stop:
                break
            part = bytes(raw[i:i + chunk])
            await self.send_audio(part)
            if self.mode != "pc":
                await asyncio.sleep((len(part) / 2.0 / rate) * 0.95)
        await self.send_json({"type": "tts_end"})
        if self.mode == "pc":
            self._mute_until = time.monotonic() + 1.2
            self.vad.reset()

    async def _speak(self, text, prefix="", pause_s=0.0):
        self._barge_stop = False
        if prefix and text.startswith(prefix):
            rest = text[len(prefix):].lstrip(" ,")
            p1 = await asyncio.to_thread(self.core.synthesize_for_device, prefix)
            p2 = await asyncio.to_thread(self.core.synthesize_for_device, rest) if rest else None
            if p1 is not None and len(p1) and p2 is not None and len(p2) and pause_s > 0:
                silence = np.zeros(int(self.core.out_rate * float(pause_s)), dtype=np.int16)
                pcm = np.concatenate([p1, silence, p2])
            else:
                parts = [p for p in (p1, p2) if p is not None and len(p)]
                pcm = np.concatenate(parts) if parts else p1
        else:
            pcm = await asyncio.to_thread(self.core.synthesize_for_device, text)
        if pcm is None or len(pcm) == 0:
            return
        await self._set_state("speaking")
        await self.send_json({"type": "tts_start", "rate": self.core.out_rate, "channels": 1})
        raw = memoryview(pcm).cast("B")
        chunk = 8192
        rate = max(1, int(self.core.out_rate))
        for i in range(0, len(raw), chunk):
            if self._barge_stop:
                break
            part = bytes(raw[i:i + chunk])
            await self.send_audio(part)
            # темповая отправка: чуть быстрее реального времени, чтобы буфер платы не переполнялся;
            # для режима «Компьютер» чанки играются целиком после tts_end — пауза не нужна
            if self.mode != "pc":
                await asyncio.sleep((len(part) / 2.0 / rate) * 0.95)
        await self.send_json({"type": "tts_end"})
        if self.mode == "pc":
            # на ПК tts_end блокирует до конца проигрывания: после него глушим приём на хвост эха
            self._mute_until = time.monotonic() + 1.2
            self.vad.reset()
