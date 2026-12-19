import json
import logging
import os
import re
import threading
import time

import numpy as np
from scipy.signal import resample_poly

from .asr import Asr
from .commands import SimpleCommands
from .config import ROOT
from .images import Images
from .llm import Llm
from .monitor import Monitor
from .people import MAX_PEOPLE, People
from .plugs import Plugs
from .qa import QaDict
from .tts import create_tts
from .unknown import UnknownQuestions
from .vision import Vision
from .weather import Weather
from .websearch import WebSearch

log = logging.getLogger("eva.core")


class EvaCore:
    """Ядро «Евы»: ASR, простые команды, розетки, LLM, TTS, зрение, картинки, монитор."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.wake_word = cfg.get("wake_word", "ева").lower()
        self._wake_re = re.compile(r"(?<![а-яёa-z])" + re.escape(self.wake_word) + r"(?![а-яёa-z])")
        log.info("Загружаю GigaAM...")
        self.asr = Asr(cfg["asr"].get("model", "v3_e2e_ctc"))
        engine = (cfg["tts"].get("engine") or "piper").strip().lower()
        log.info("Загружаю TTS (%s)...", engine)
        self.tts = create_tts(cfg, ROOT)
        log.info("TTS готов: %s, %d Гц", self.tts.model_path, self.tts.sample_rate)
        self.llm = Llm(cfg)
        self.vision = Vision(cfg)
        self.weather = Weather(cfg)
        self.images = Images(cfg)
        self.websearch = WebSearch(cfg)
        self.commands = SimpleCommands(cfg)
        self.monitor = Monitor()
        self.plugs = Plugs(cfg)
        qc = cfg.get("qa", {})
        self.qa_enabled = bool(qc.get("enabled", True))
        qa_path = qc.get("store", "qa.json")
        if not os.path.isabs(qa_path):
            qa_path = os.path.join(ROOT, qa_path)
        self.qa = QaDict(qa_path)
        uc = cfg.get("unknown", {})
        self.unknown_enabled = bool(uc.get("enabled", True))
        unknown_path = uc.get("store", "unknown.json")
        if not os.path.isabs(unknown_path):
            unknown_path = os.path.join(ROOT, unknown_path)
        self.unknown_path = unknown_path
        self.unknown = UnknownQuestions(unknown_path)
        people_store = cfg.get("people", {}).get("store", "people.json")
        if not os.path.isabs(people_store):
            people_store = os.path.join(ROOT, people_store)
        self.people_store = people_store
        self.people = People(people_store)
        self._enroll_until = 0.0
        self._current = ""
        self._greet_re = re.compile(
            r"^(?:здравствуй(?:те)?|привет|добрый (?:день|вечер)|доброе утро)[,\s]+(?:(?:это|я|меня зовут)\s+)?([а-яa-z][а-яa-z\-]{1,20})$"
        )
        self._name_me_re = re.compile(r"(?:меня зовут|зови(?:те)? меня|я)\s+([а-яa-z][а-яa-z\-]{1,20})")
        self.ack_wake = cfg.get("ack_wake", "Слушаю")
        self.ack_command = cfg.get("ack_command", "Выполняю")
        self.followup_seconds = float(cfg.get("followup_seconds", 8))
        self.tts_voices = self.voices()
        self.voice_gender = self._gender_for_voice(getattr(self.tts, "voice_name", "")) or "female"
        self.gain_percent = int(cfg.get("audio", {}).get("gain_percent", 200))
        self.fw_version = ""
        self.voice_mode = "esp32"
        self._voice_mode_cb = None
        self._say_cb = None
        self.ui_seq = 0
        self.ui_target = None
        self.ui_click_seq = 0
        self.ui_click = None
        self._image_re = re.compile(
            r"(?:^|\b)(?:покажи|показать|показывай|продемонстрируй|выведи|отобрази)\s+(?:мне\s+)?(?:на\s+экране\s+|на\s+экране\s+)?(?:картинку|фото|изображение|фотографию)?\s*(.+?)\s*$",
            re.I,
        )
        self._link_re = re.compile(
            r"^(?:(?:покажи|показать|показывай|найди|найти|поищи|дай|дать|выведи|вывести|открой|отобразить|пришли|прислать|скинь|скинуть)\s+)?"
            r"(?:мне\s+)?"
            r"(?:ссылки|ссылок|ссылку|ссылочки)\s+"
            r"(?:(?:на|для|к)\s+)?"
            r"(?:(?:фото|фотографию|фотографии|фотографий|фотку|фоток|картинку|картинки|картинок|изображение|изображения|изображений|снимок|снимки|снимков)\s*)?"
            r"(.*?)\s*$",
            re.I,
        )
        self._photo_words_re = re.compile(r"(?i)(фото|фотк|фотограф|картинк|изображен|снимк)")
        self._web_re = re.compile(
            r"^(?:найди|найти|поищи|поискать|поиск|погугли|погуглить|загугли|загуглить|гугли|ищи)\s+"
            r"(?:(?:мне|для меня)\s+)?"
            r"(?:(?:в\s+интернете|в\s+сети|онлайн)\s*)?"
            r"(?:(?:информацию|сведения|данные)\s+)?(?:(?:о|об|про)\s+)?"
            r"(.+?)\s*$",
            re.I,
        )
        self._whatis_re = re.compile(
            r"^(?:что\s+такое|кто\s+такой|кто\s+такая|кто\s+такие|что\s+за|"
            r"расскажи\s+(?:мне\s+)?(?:о|об|про)|скажи\s+(?:что\s+такое|кто\s+такой))\s+(.+?)\s*$",
            re.I,
        )
        self._links = None
        self._links_seq = 0
        self._image = None
        self._image_seq = 0
        self._see_re = re.compile(
            r"(что (\u0442\u044b )?\u0432\u0438\u0434\u0438\u0448\u044c|\u0447\u0442\u043e \u043d\u0430 (\u0441\u0442\u043e\u043b\u0435|\u044d\u043a\u0440\u0430\u043d\u0435|\u043a\u0430\u0440\u0442\u0438\u043d\u043a\u0435)|\u043f\u043e\u0441\u043c\u043e\u0442\u0440\u0438|\u043e\u043f\u0438\u0448\u0438|\u0447\u0442\u043e \u043f\u0435\u0440\u0435\u0434 \u0442\u043e\u0431\u043e\u0439|\u043a\u043e\u0433\u043e \u0432\u0438\u0434\u0438\u0448\u044c|\u0432\u0438\u0434\u0438\u0448\u044c \u043a\u0430\u043c\u0435\u0440\u043e\u0439)"
        )
        self.in_rate = int(cfg.get("audio", {}).get("in_rate", 16000))
        self.out_rate = int(cfg.get("audio", {}).get("out_rate", 16000))
        self._lock = threading.Lock()

    def set_voice_mode(self, mode):
        m = str(mode or "").strip().lower()
        if m not in ("esp32", "pc"):
            return False, "неизвестный режим: нужен esp32 или pc"
        cb = self._voice_mode_cb
        if cb is not None:
            try:
                err = cb(m)
            except Exception as exc:
                log.exception("Ошибка смены голосового режима")
                return False, str(exc)
            if err:
                return False, err
        self.voice_mode = m
        log.info("Голосовой режим: %s", "ESP32" if m == "esp32" else "Компьютер")
        return True, None

    def voices(self):
        t = self.cfg["tts"]
        if (t.get("engine") or "piper").strip().lower() == "silero":
            return {
                "female": [("kseniya", "Женский — Ксения"), ("xenia", "Женский — Ксения (англ. имя)"), ("baya", "Женский — Бая")],
                "male": [("aidar", "Мужской — Айдар"), ("eugene", "Мужской — Евгений")],
            }
        return {
            "female": [("ru_RU-irina-medium", "Женский — Ирина"), ("ru_RU-natasha-medium", "Женский — Наташа")],
            "male": [("ru_RU-denis-medium", "Мужской — Денис"), ("ru_RU-dmitri-medium", "Мужской — Дмитрий"), ("ru_RU-ruslan-medium", "Мужской — Руслан")],
        }

    def _gender_for_voice(self, name):
        name = (name or "").strip()
        for g, lst in (self.tts_voices or {}).items():
            for v, _ in lst:
                if v == name:
                    return g
        return ""

    @property
    def current_voice(self):
        name = getattr(self.tts, "voice_name", "") or self.cfg["tts"].get("voice", "")
        g = self._gender_for_voice(name)
        if g:
            return name
        voices = self.tts_voices.get(self.voice_gender) or []
        return voices[0][0] if voices else name

    def _save_config_value(self, section, key, value):
        try:
            path = os.path.join(ROOT, "config.json")
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            cfg.setdefault(section, {})[key] = value
            with open(path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            log.exception("Не удалось сохранить %s.%s в config.json", section, key)

    def set_voice(self, gender, voice=None):
        """Переключает голос на лету (Silero: общий torch-объект модели, меняется только speaker)."""
        if (self.cfg["tts"].get("engine") or "").strip().lower() != "silero":
            return False
        g = "male" if str(gender).lower() in ("male", "m", "мужской", "муж") else "female"
        voice = (voice or "").strip() or None
        if voice:
            found = self._gender_for_voice(voice)
            if found:
                g = found
        voices = self.tts_voices.get(g) or []
        if not voices:
            return False
        ids = [v for v, _ in voices]
        use = voice if voice in ids else voices[0][0]
        with self._lock:
            self.tts.voice_name = use
            self.tts.model_path = "silero:%s:%s" % (getattr(self.tts, "speaker_model", "v5_ru"), use)
            self.voice_gender = g
        self.cfg["tts"]["voice"] = use
        self.cfg["tts"]["gender"] = g
        self._save_config_value("tts", "voice", use)
        self._save_config_value("tts", "gender", g)
        log.info("Голос TTS: %s (%s)", use, g)
        return True

    def _people_reload(self):
        self.people = People(self.people_store)

    def people_snapshot(self):
        cur = self.people.find_by_name(self._current) if self._current else None
        return {
            "people": self.people.list(),
            "current": (cur or {}).get("name", ""),
            "max": MAX_PEOPLE,
            "enrolling": self.enrolling(),
            "threshold": round(self.people.threshold, 4),
        }

    def enrolling(self):
        return time.monotonic() < self._enroll_until

    def enroll_start(self, seconds=60):
        self._enroll_until = time.monotonic() + float(seconds)
        return "Давайте знакомиться! Меня зовут Ева. А как зовут вас?"

    def enroll_cancel(self):
        self._enroll_until = 0.0

    def extract_name(self, text):
        t = (text or "").strip().lower().replace("ё", "е")
        t = re.sub(r"[^а-яa-z\s\-]", " ", t)
        t = re.sub(r"\s+", " ", t)
        m = self._name_me_re.search(t)
        if m:
            return m.group(1).capitalize()
        words = [w for w in t.split(" ") if len(w) >= 2]
        if len(words) == 1:
            return words[0].capitalize()
        return None

    def enroll_person(self, name, pcm, sample_rate=16000):
        nm = re.sub(r"\s+", " ", (name or "").strip()).strip(" .,!?").capitalize()
        if not nm:
            return False, "Не расслышала имя. Повторите, пожалуйста."
        p = self.people.find_by_name(nm)
        if p is None:
            p, err = self.people.add(nm)
            if err:
                self._enroll_until = 0.0
                return False, "Не получилось записать: %s." % err
        ok, err = self.people.add_voice(p["id"], pcm, sample_rate)
        self._enroll_until = 0.0
        self._current = nm
        if not ok:
            return True, "Приятно познакомиться, %s! Имя записала, но голос не удалось разобрать." % nm
        return True, "Приятно познакомиться, %s! Я запомнила и ваше имя, и ваш голос." % nm

    def identify_speaker(self, pcm, sample_rate=16000):
        name, dist = self.people.identify(pcm, sample_rate)
        if name:
            self._current = name
        return name

    def parse_greeting(self, text):
        t = (text or "").strip().lower().replace("ё", "е")
        t = re.sub(r"\s+", " ", t).strip(" .,!?")
        m = self._greet_re.match(t)
        return m.group(1).capitalize() if m else None

    def is_switch_phrase(self, text):
        return self.parse_greeting(text) is not None

    def switch_person(self, name):
        p = self.people.find_by_name(name)
        if p is None:
            return None
        self._current = p["name"]
        return p["name"]

    def set_current_person(self, name):
        p = self.people.find_by_name(name)
        if p is None:
            return False
        self._current = p["name"]
        return True

    def people_remove(self, pid):
        p = self.people.find(pid)
        if p is not None and self.people.remove(pid):
            if self._current and self._current.lower() == p.get("name", "").lower():
                self._current = ""
            return True
        return False

    def people_rename(self, pid, name, aliases=None):
        p, err = self.people.update(pid, name=name, aliases=aliases)
        if err:
            return False, err
        if self._current and p and self._current.lower() == p["name"].lower():
            self._current = p["name"]
        return True, None

    def personalize(self, reply):
        cur = self._current
        if not cur or not reply:
            return reply
        first = reply.split("!", 1)
        if len(first) == 2 and first[0].strip().lower() in ("здравствуйте", "здравствуй", "привет", "добрый день", "доброе утро", "добрый вечер"):
            return "%s, %s!%s" % (first[0].strip(), cur, first[1])
        low = reply.strip().lower()
        if low.startswith(("здравствуйте", "здравствуй", "привет", "приятно познакомиться", cur.lower())):
            return reply
        body = reply
        if body[:1].isupper() and (len(body) < 2 or not body[1].isupper()):
            body = body[0].lower() + body[1:]
        return "%s, %s" % (cur, body)

    def save_answer(self, question, answer):
        """Сохраняет правильный ответ на заданный вопрос: обновляет словарь или добавляет новую запись, убирает вопрос из непонятных."""
        q = (question or "").strip()
        a = (answer or "").strip()
        if not q or not a:
            return False, "нужны вопрос и ответ"
        item = self.qa.lookup(q)
        if item is not None:
            self.qa.update(item["id"], answer=a)
            updated = True
        else:
            if self.qa.add(q, a) is None:
                return False, "не удалось сохранить в словарь"
            updated = False
        self.unknown.remove_by_text(q)
        return True, ("обновлено" if updated else "добавлено")

    def set_wake_word(self, word):
        w = re.sub(r"\s+", " ", (word or "").strip().lower())
        if not w or len(w) > 40:
            return False
        self.wake_word = w
        self._wake_re = re.compile(r"(?<![а-яёa-z])" + re.escape(w) + r"(?![а-яёa-z])")
        self.cfg["wake_word"] = w
        try:
            path = os.path.join(ROOT, "config.json")
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            cfg["wake_word"] = w
            with open(path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            log.exception("Не удалось сохранить wake_word в config.json")
        log.info("Слово пробуждения: «%s»", w)
        return True

    def voice_settings(self):
        return {
            "engine": (self.cfg["tts"].get("engine") or "piper").lower(),
            "gender": self.voice_gender,
            "voice": self.current_voice,
            "wake_word": self.wake_word,
            "engine_names": {"silero": "Silero TTS v5 (онлайн-качество, 5 голосов)", "piper": "Piper (лёгкий, без torch)"},
            "gender_names": {"female": "Женский", "male": "Мужской"},
            "voices": {g: [{"id": v, "label": l} for v, l in lst] for g, lst in self.tts_voices.items()},
        }

    def split_wake(self, text):
        low = text.lower().replace("\u0451", "\u0435")
        m = self._wake_re.search(low)
        if not m:
            return False, text
        rest = (text[:m.start()] + text[m.end():]).strip(" ,.!?\u2014-\t\n")
        return True, rest

    def transcribe(self, audio, sample_rate=16000):
        with self._lock:
            return self.asr.transcribe(audio, sample_rate=sample_rate)

    def process_text(self, text, wake_required=True, source="ESP32", raw_text=None):
        """Возвращает {'reply': str, 'actions': list, 'ignored': bool}; ведёт запись в мониторе."""
        raw = (text or "").strip()
        if not raw:
            return {"reply": "", "actions": [], "ignored": True}
        monitor_raw = (raw_text or raw).strip()
        if wake_required:
            has_wake, rest = self.split_wake(raw)
            if not has_wake:
                return {"reply": "", "actions": [], "ignored": True}
            text = rest
            if not text:
                eid = self.monitor.begin(source, monitor_raw, "")
                self.monitor.update(eid, status="done", stage="\u0417\u0430\u043f\u0440\u043e\u0441 \u0432\u044b\u043f\u043e\u043b\u043d\u0435\u043d", reply=self.ack_wake)
                self.monitor.finish(eid, self.ack_wake)
                return {"reply": self.ack_wake, "actions": [], "ignored": False}
        else:
            text = raw
        eid = self.monitor.begin(source, monitor_raw, text)
        self.monitor.update(eid, status="thinking", stage="\u0418\u0434\u0451\u0442 \u043f\u043e\u0434\u0433\u043e\u0442\u043e\u0432\u043a\u0430 \u043e\u0442\u0432\u0435\u0442\u0430")
        try:
            out = self._dispatch(text)
        except Exception as exc:
            log.exception("Ошибка обработки запроса")
            out = {"reply": "\u0418\u0437\u0432\u0438\u043d\u0438\u0442\u0435, \u043f\u0440\u043e\u0438\u0437\u043e\u0448\u043b\u0430 \u043e\u0448\u0438\u0431\u043a\u0430: %s" % exc, "actions": []}
        out.setdefault("ignored", False)
        if out.get("reply") and not out.get("ignored"):
            out["reply"] = self.personalize(out["reply"])
        if not out.get("ignored") and not out.get("donno") and out.get("reply"):
            unanswered = out.get("llm") and (self._is_uncertain(out["reply"]) or not (out.get("reply") or "").strip())
            if unanswered:
                self.unknown.add(text, source, out.get("reply", ""))
        img = self.current_image()
        self.monitor.finish(eid, out.get("reply", ""), out.get("actions", []), image=bool(img))
        if img:
            self.monitor.update(eid, image_title=img.get("title", ""), image_id=img.get("seq"),
                                image_time=img.get("time"), has_video=bool(img.get("video")))
        if out.get("links"):
            self.monitor.update(eid, links=out.get("links") or [], links_topic=out.get("topic") or "")
        return out

    def set_image(self, jpeg=None, title="", query="", video=None):
        with self._lock:
            self._image_seq += 1
            self._image = {
                "seq": self._image_seq,
                "title": title,
                "query": query,
                "jpeg": jpeg,
                "video": video,
                "time": time.strftime("%H:%M:%S"),
            }
        return self._image.get("seq")

    def _dispatch(self, text):
        greet = self.parse_greeting(text)
        if greet:
            known = self.switch_person(greet)
            if known:
                return {"reply": "Здравствуйте, %s! Рада вас слышать." % known, "actions": [], "ignored": False}
            return {
                "reply": "Здравствуйте! Я не знаю имени %s. Давайте познакомимся — нажмите «Знакомство с Евой» в панели." % greet,
                "actions": [], "ignored": False,
            }
        ui = self._parse_ui_command(text)
        if ui:
            tab, fold, name = ui
            self.ui_seq += 1
            self.ui_target = {"tab": tab, "fold": fold, "name": name, "seq": self.ui_seq, "time": time.strftime("%H:%M:%S")}
            return {"reply": "Перехожу в раздел «%s»." % name, "actions": [], "ignored": False}
        uic = self._parse_ui_click(text)
        if uic:
            btn_id, bname = uic
            self.ui_click_seq += 1
            self.ui_click = {"id": btn_id, "name": bname, "seq": self.ui_click_seq,
                             "token": str(time.time()), "time": time.strftime("%H:%M:%S")}
            return {"reply": "Нажимаю кнопку «%s»." % bname, "actions": [], "ignored": False}
        res = self.commands.handle(text)
        if res is not None:
            reply, actions = res
            return {"reply": reply, "actions": actions, "ignored": False}
        if self.weather.enabled:
            w = self.weather.answer(text)
            if w:
                return {"reply": w, "actions": [], "ignored": False}
        if self.plugs.enabled:
            pr = self.plugs.handle_command(text)
            if pr is not None:
                reply, actions = pr
                return {"reply": reply, "actions": actions, "ignored": False}
        if self.qa_enabled:
            item = self.qa.lookup(text)
            if item is not None:
                return {"reply": self.qa.pick(item), "actions": [], "ignored": False}
        ml = self._link_re.match(text.strip())
        if ml:
            if self._photo_words_re.search(text):
                return self.show_photo_links(ml.group(1))
            return self.show_web_search(ml.group(1))
        mw = self._web_re.match(text.strip())
        if mw:
            return self.show_web_search(mw.group(1))
        mw2 = self._whatis_re.match(text.strip())
        if mw2:
            return self.show_web_search(mw2.group(1))
        if self._see_re.search(text.lower().replace("\u0451", "\u0435")):
            return {"reply": self.see(text), "actions": [], "ignored": False}
        m = self._image_re.match(text)
        if m:
            q = m.group(1).strip(" ?!.,")
            if q.lower() in ("видео", "ролик", "фильм") and self._image and self._image.get("query"):
                q2 = self._image["query"]
                vurl, vtitle = self.images.fetch_topic_video(q2)
                if vurl:
                    with self._lock:
                        self._image["video"] = vurl
                    return {"reply": "Показываю видео: %s." % (vtitle or q2), "actions": [], "ignored": False}
                return {"reply": "Видео по запросу «%s» не нашлось." % q2, "actions": [], "ignored": False}
            return self.show_image(q)
        with self._lock:
            reply = self.llm.chat(text)
        return {"reply": reply, "actions": [], "ignored": False, "llm": True}

    UI_SECTIONS = (
        ("монитор запросов", "p-monitor", "", "Монитор запросов"),
        ("монитор вывода текстовых запросов", "p-monitor", "", "Монитор запросов"),
        ("монитор", "p-monitor", "", "Монитор запросов"),
        ("камера", "p-cam", "", "Камера"),
        ("голос и пробуждение", "p-voice", "", "Голос и пробуждение"),
        ("голос", "p-voice", "", "Голос и пробуждение"),
        ("пробуждение", "p-voice", "", "Голос и пробуждение"),
        ("словарь вопросов и ответов", "p-qa", "", "Словарь вопросов и ответов"),
        ("словарь", "p-qa", "", "Словарь вопросов и ответов"),
        ("вопросы и ответы", "p-qa", "", "Словарь вопросов и ответов"),
        ("редактирование ответов", "p-answers", "", "Редактирование ответов"),
        ("ответы", "p-answers", "", "Редактирование ответов"),
        ("непонятные вопросы", "p-unknown", "", "Непонятные вопросы"),
        ("непонятные", "p-unknown", "", "Непонятные вопросы"),
        ("умные розетки", "p-plugs", "", "Умные розетки"),
        ("розетки", "p-plugs", "", "Умные розетки"),
        ("проверка текстом", "p-text", "", "Проверка текстом"),
        ("описание программы", "p-desc", "", "Описание программы"),
        ("описание", "p-desc", "", "Описание программы"),
        ("громкость", "", "fold-vol", "Громкость"),
        ("усиление", "", "fold-vol", "Громкость"),
    )

    def _parse_ui_command(self, text):
        raw = text or ""
        has_wake, rest = self.split_wake(raw)
        if has_wake and rest.strip():
            raw = rest
        t = raw.strip().lower().replace("ё", "е")
        t = re.sub(r"[«»\"'`„“”()]", " ", t)
        t = re.sub(r"[.,!?;:—–-]+", " ", t)
        t = re.sub(r"\s+", " ", t).strip()
        m = re.match(
            r"(?:перейди|переходи|перейти|перейдем|переведи|перевести|открой|открыть|открывай|"
            r"зайди|зайти|заходи|пойди|иди|покажи|показать|переключись|переключить|переключи)\s+"
            r"(?:(?:в|во|на)\s+)?(?:(?:раздел|вкладку|окно|страницу|панель)\s*)?(.+)$",
            t,
        )
        if not m:
            return None
        name = m.group(1).strip()
        if not name:
            return None
        best = None
        for key, tab, fold, title in sorted(self.UI_SECTIONS, key=lambda x: -len(x[0])):
            score = 0
            if name == key:
                score = 1000 + len(key)
            elif name.startswith(key):
                score = 500 + len(key)
            elif len(name) >= 4 and key.startswith(name):
                score = 300 + len(name)
            else:
                n = min(len(name), len(key))
                if n >= 4 and name[:4] == key[:4]:
                    common = 0
                    while common < n and name[common] == key[common]:
                        common += 1
                    if common >= 4:
                        score = 100 + common
            if score and (best is None or score > best[0]):
                best = (score, tab, fold, title)
        if not best:
            return None
        return best[1], best[2], best[3]

    UI_BUTTONS = (
        ("очистить монитор", "mon-clear", "Очистить монитор"),
        ("очистить список", "unk-clear", "Очистить список"),
        ("очистить непонятные вопросы", "unk-clear", "Очистить список"),
        ("очистить монитор вывода текстовых запросов", "tm-clear", "Очистить"),
        ("очистить текстовый монитор", "tm-clear", "Очистить"),
        ("очистить вывод", "tm-clear", "Очистить"),
        ("очистить", "tm-clear", "Очистить"),
        ("перегрузить сервер", "srv-restart", "Перегрузить сервер"),
        ("перезагрузить сервер", "srv-restart", "Перегрузить сервер"),
        ("перезапустить сервер", "srv-restart", "Перегрузить сервер"),
        ("режим esp32", "mode-esp32", "ESP32"),
        ("esp32", "mode-esp32", "ESP32"),
        ("режим компьютер", "mode-pc", "Компьютер"),
        ("компьютер", "mode-pc", "Компьютер"),
        ("применить громкость", "vol-apply", "Применить"),
        ("громкость применить", "vol-apply", "Применить"),
        ("применить голос", "v-apply", "Применить голос"),
        ("сохранить слово", "w-save", "Сохранить слово"),
        ("знакомство с евой", "pl-enroll", "Знакомство с Евой"),
        ("знакомство", "pl-enroll", "Знакомство с Евой"),
        ("добавить имя", "pl-add", "Добавить имя"),
        ("добавить розетку", "p-add", "Добавить розетку"),
        ("найти розетку", "plug-find", "Найти розетку"),
        ("спросить", "send", "Спросить"),
        ("сохранить", "qa-save", "Сохранить"),
        ("новая запись", "qa-reset", "Новая запись"),
        ("применить словарь", "qa-apply", "Применить"),
    )

    def _parse_ui_click(self, text):
        raw = text or ""
        has_wake, rest = self.split_wake(raw)
        if has_wake and rest.strip():
            raw = rest
        t = raw.strip().lower().replace("ё", "е")
        t = re.sub(r"[«»\"'`„“”()]", " ", t)
        t = re.sub(r"[.,!?;:—–-]+", " ", t)
        t = re.sub(r"\s+", " ", t).strip()
        m = re.match(
            r"(?:нажми|нажать|нажимай|нажму|жми|надави)\s+"
            r"(?:(?:на|по)\s+)?(?:(?:кнопку|кнопка|кнопочку|кнопке)\s*)?(.+)$",
            t,
        )
        if not m:
            return None
        name = m.group(1).strip()
        if not name:
            return None
        best = None
        for key, btn_id, title in sorted(self.UI_BUTTONS, key=lambda x: -len(x[0])):
            score = 0
            if name == key:
                score = 1000 + len(key)
            elif name.startswith(key):
                score = 500 + len(key)
            elif len(name) >= 4 and key.startswith(name):
                score = 300 + len(name)
            else:
                n = min(len(name), len(key))
                if n >= 4 and name[:4] == key[:4]:
                    common = 0
                    while common < n and name[common] == key[common]:
                        common += 1
                    if common >= 4:
                        score = 100 + common
            if score and (best is None or score > best[0]):
                best = (score, btn_id, title)
        if not best:
            return None
        return best[1], best[2]

    def parse_memorize(self, text):
        """Команда «запомни» / «запиши» (с словом пробуждения или без) → 'запомни' | 'запиши' | None."""
        t = (text or "").strip().lower().replace("ё", "е")
        t = re.sub(r"[.,!:;]+", " ", t)
        t = re.sub(r"\s+", " ", t).strip()
        has, rest = self.split_wake(t)
        if has:
            t = rest
        if t in ("запомни", "запиши", "запомни это", "запиши это", "запомни пожалуйста", "запиши пожалуйста", "запиши это пожалуйста", "запомни это пожалуйста"):
            return "запиши" if "запис" in t else "запомни"
        return None

    @staticmethod
    def _is_uncertain(reply):
        low = (reply or "").lower()
        markers = (
            "не знаю", "не могу", "не понимаю", "не понял", "не поняла", "не имею",
            "нет информации", "нет данных", "нет доступа", "затрудняюсь", "не уверен", "не уверена",
            "не смог", "не смогла", "не нашла", "не нашёл", "не удалось", "не умею",
            "к сожалению", "извините", "i don't know", "i do not know", "i'm sorry", "i cannot", "i can't",
        )
        return any(m in low for m in markers)

    def see(self, text):
        if not self.vision.available():
            return "\u042f \u043f\u043e\u043a\u0430 \u043d\u0435 \u0432\u0438\u0436\u0443: \u043d\u0435 \u0443\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d\u043e \u0437\u0440\u0435\u043d\u0438\u0435 (\u043c\u043e\u0434\u0443\u043b\u044c OpenCV)."
        jpeg, err = self.vision.snapshot_jpeg()
        if err or not jpeg:
            return "\u041d\u0435 \u043f\u043e\u043b\u0443\u0447\u0438\u043b\u043e\u0441\u044c \u043f\u043e\u0441\u043c\u043e\u0442\u0440\u0435\u0442\u044c: %s." % (err or "\u043d\u0435\u0442 \u043a\u0430\u0434\u0440\u0430")
        if not self.llm.vision_model:
            return "\u041a\u0430\u043c\u0435\u0440\u0430 \u0440\u0430\u0431\u043e\u0442\u0430\u0435\u0442, \u043d\u043e \u0432 \u043d\u0430\u0441\u0442\u0440\u043e\u0439\u043a\u0430\u0445 \u043d\u0435 \u0432\u044b\u0431\u0440\u0430\u043d\u0430 \u043c\u043e\u0434\u0435\u043b\u044c \u0437\u0440\u0435\u043d\u0438\u044f."
        with self._lock:
            if self.llm.vision_model:
                desc_en = self.llm.describe_image("Describe briefly what is visible in the photo.", jpeg)
                if desc_en:
                    return self.llm.answer_about_image(text, desc_en)
            return self.llm.chat(text, image_jpeg=jpeg)

    def show_photo_links(self, query):
        topic = (query or "").strip(" ?!.,;:")
        if not topic:
            return {"reply": "На какую тему искать ссылки на фото?", "actions": [], "ignored": False}
        if not self.images.enabled:
            return {"reply": "Поиск ссылок на фото отключён в настройках.", "actions": [], "ignored": False}
        links = self.images.search_photo_links(topic, limit=10)
        if not links:
            return {"reply": "Ссылки на фото по теме «%s» не нашлись." % topic, "actions": [], "ignored": False}
        with self._lock:
            self._links_seq += 1
            self._links = {"seq": self._links_seq, "topic": topic, "links": links, "time": time.strftime("%H:%M:%S")}
        return {
            "reply": "Нашла ссылок на фото по теме «%s»: %d — смотрите в окне монитора." % (topic, len(links)),
            "actions": [],
            "ignored": False,
            "links": links,
            "topic": topic,
        }

    def show_web_search(self, query):
        topic = (query or "").strip(" ?!.,;:")
        if not topic:
            return {"reply": "Что именно найти в интернете?", "actions": [], "ignored": False}
        ws = getattr(self, "websearch", None)
        if ws is None or not ws.enabled:
            return {"reply": "Поиск в интернете отключён в настройках.", "actions": [], "ignored": False}
        found = ws.search(topic, limit=8)
        if not found:
            return {"reply": "В интернете по запросу «%s» ничего не нашлось." % topic, "actions": [], "ignored": False}
        links = [{
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "page": "",
            "snippet": r.get("snippet", ""),
        } for r in found]
        with self._lock:
            self._links_seq += 1
            self._links = {"seq": self._links_seq, "topic": topic, "links": links, "time": time.strftime("%H:%M:%S")}
        return {
            "reply": "Нашла в интернете по запросу «%s»: %d ссылок — смотрите в окне монитора." % (topic, len(links)),
            "actions": [],
            "ignored": False,
            "links": links,
            "topic": topic,
        }

    def show_image(self, query):
        query = (query or "").strip(" ?!.,")
        if not query:
            return {"reply": "\u0427\u0442\u043e \u0438\u043c\u0435\u043d\u043d\u043e \u043f\u043e\u043a\u0430\u0437\u0430\u0442\u044c?", "actions": [], "ignored": False}
        if not self.images.available():
            return {"reply": "\u041d\u0435 \u043c\u043e\u0433\u0443 \u043f\u043e\u043a\u0430\u0437\u0430\u0442\u044c \u043a\u0430\u0440\u0442\u0438\u043d\u043a\u0443: \u043d\u0435 \u0443\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d \u043c\u043e\u0434\u0443\u043b\u044c Pillow.", "actions": [], "ignored": False}
        video_url, video_title = self.images.fetch_topic_video(query)
        from .images import clean_topic
        base = clean_topic(query)
        topic = self.images.resolve_topic(base)
        video_url, video_title = self.images.fetch_topic_video(topic)
        if not video_url and base != topic:
            video_url, video_title = self.images.fetch_topic_video(base)
        jpeg, title = self.images.fetch_topic_image(topic)
        if not jpeg and not video_url:
            return {"reply": "\u041d\u0435 \u0441\u043c\u043e\u0433\u043b\u0430 \u0437\u0430\u0433\u0440\u0443\u0437\u0438\u0442\u044c \u043a\u0430\u0440\u0442\u0438\u043d\u043a\u0443 \u043f\u043e \u0437\u0430\u043f\u0440\u043e\u0441\u0443 \u00ab%s\u00bb." % query, "actions": [], "ignored": False}
        prepared = self.images.prepare_jpeg(jpeg, 360) if jpeg else None
        if not jpeg:
            title = None
        with self._lock:
            self._image_seq += 1
            self._image = {
                "seq": self._image_seq,
                "title": title or video_title or query,
                "query": query,
                "jpeg": prepared,
                "video": video_url,
                "time": time.strftime("%H:%M:%S"),
            }
        if video_url and jpeg:
            reply = "\u041f\u043e\u043a\u0430\u0437\u044b\u0432\u0430\u044e: %s \u2014 \u0444\u043e\u0442\u043e \u0438 \u0432\u0438\u0434\u0435\u043e." % (title or video_title or query)
        elif video_url:
            reply = "\u041f\u043e\u043a\u0430\u0437\u044b\u0432\u0430\u044e \u0432\u0438\u0434\u0435\u043e: %s." % (video_title or query)
        else:
            reply = "\u041f\u043e\u043a\u0430\u0437\u044b\u0432\u0430\u044e: %s." % title
        return {
            "reply": reply,
            "actions": [],
            "ignored": False,
        }

    def current_image(self):
        with self._lock:
            im = dict(self._image) if self._image else None
        return im

    def image_jpeg(self):
        with self._lock:
            if not self._image:
                return None
            im = self._image
            return {"id": im["seq"], "title": im["title"], "jpeg": im.get("jpeg"), "video": im.get("video"), "time": im["time"]}

    def image_info(self):
        with self._lock:
            if not self._image:
                return None
            im = self._image
            return {
                "id": im["seq"],
                "title": im["title"],
                "time": im["time"],
                "has_image": bool(im.get("jpeg")),
                "has_video": bool(im.get("video")),
                "video": im.get("video") or "",
            }

    def clear_image(self):
        with self._lock:
            self._image = None

    def set_volume(self, percent):
        p = int(percent)
        if p < 50:
            p = 50
        if p > 400:
            p = 400
        self.gain_percent = p
        try:
            path = os.path.join(ROOT, "config.json")
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            cfg.setdefault("audio", {})["gain_percent"] = p
            with open(path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            log.exception("Не удалось сохранить громкость в config.json")
        log.info("Громкость PCM: %d%%", p)
        return p

    def synthesize(self, text):
        with self._lock:
            return self.tts.synthesize(text)

    def synthesize_for_device(self, text):
        pcm = self.synthesize(text)
        if len(pcm) == 0 or self.out_rate == self.tts.sample_rate:
            return pcm
        data = pcm.astype(np.float32) / 32768.0
        data = resample_poly(data, self.out_rate, self.tts.sample_rate).astype(np.float32)
        data = np.clip(data, -1.0, 1.0)
        return (data * 32767.0).astype(np.int16)
