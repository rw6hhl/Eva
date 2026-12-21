import json
import logging
import os
import random
import re
import threading
import time
import urllib.parse

import numpy as np
from scipy.signal import resample_poly

from .actions_store import ACTION_TYPES, CommandActions
from .answer_urls import AnswerUrls, parse_urls
from .asr import Asr
from .commands import SimpleCommands
from .config import ROOT
from .images import Images
from .llm import Llm
from .modes import CoughTrainer, PhraseBook, detect_sound_text, match_polite_text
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
        au_cfg = cfg.get("answer_urls") or {}
        au_store = au_cfg.get("store", "answer_urls.json") if isinstance(au_cfg, dict) else "answer_urls.json"
        if not os.path.isabs(au_store):
            au_store = os.path.join(ROOT, au_store)
        self.answer_urls_path = au_store
        self.answer_urls = AnswerUrls(au_store)
        self.commands = SimpleCommands(cfg)
        self.monitor = Monitor()
        self.phrases = PhraseBook()
        try:
            self.phrases.set_custom(((cfg.get("modes") or {}).get("custom_phrases") or {}))
        except Exception:
            log.exception("Не удалось загрузить свои фразы режимов")
        self.cough_train = CoughTrainer(os.path.join(ROOT, "cough_train.json"))
        self.cough_training = False
        self.last_activity = time.time()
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
        ca_cfg = cfg.get("command_actions") or {}
        ca_path = ca_cfg.get("store", "command_actions.json") if isinstance(ca_cfg, dict) else "command_actions.json"
        if not os.path.isabs(ca_path):
            ca_path = os.path.join(ROOT, ca_path)
        self.command_actions_path = ca_path
        self.command_actions = CommandActions(ca_path)
        people_store = cfg.get("people", {}).get("store", "people.json")
        if not os.path.isabs(people_store):
            people_store = os.path.join(ROOT, people_store)
        self.people_store = people_store
        self.people = People(people_store)
        try:
            vf_cfg = cfg.get("voice_filter") or {}
            thr = vf_cfg.get("threshold")
            if thr is not None:
                self.people.threshold = max(0.005, min(0.10, float(thr)))
                log.info("Порог распознавания голоса из config: %.4f", self.people.threshold)
        except Exception:
            log.exception("Не удалось прочитать voice_filter.threshold")
        self._enroll_until = 0.0
        self._enroll_for = ""
        self._current = ""
        try:
            pcfg = cfg.get("people")
            if isinstance(pcfg, dict) and pcfg.get("current"):
                saved = str(pcfg.get("current") or "")
                if saved and self.people.find_by_name(saved) is not None:
                    self._current = saved
        except Exception:
            self._current = ""
        self._last_voice = {"name": "", "dist": None, "who": None, "time": ""}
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
        self.ui_voice_seq = 0
        self.ui_voice = None
        self._voice_pick_until = 0.0
        self._enroll_voice_taken = 0
        self._last_reply = ""
        self._last_reply_ts = 0.0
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
            r"(что\s+(?:ты\s+)?(?:сейчас\s+)?видишь"
            r"|что\s+(?:сейчас\s+)?видно"
            r"|что\s+на\s+(?:столе|экране|картинке|камере|снимке|фото|кадре)"
            r"|что\s+(?:перед\s+тобой|у\s+тебя\s+перед\s+глазами)"
            r"|кого\s+(?:ты\s+)?видишь"
            r"|видишь\s+камерой"
            r"|посмотри\s+на\s+камеру"
            r"|посмотри\s+в\s+камеру"
            r"|посмотри,?\s+что\s+(?:ты\s+)?(?:видишь|видно)"
            r"|опиши,?\s+что\s+(?:ты\s+)?(?:видишь|видно|на)"
            r"|опиши"
            r"|посмотри"
            r")"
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

    def _modes_cfg(self):
        m = self.cfg.get("modes")
        if not isinstance(m, dict):
            m = {}
            self.cfg["modes"] = m
        return m

    @staticmethod
    def _norm_hhmm(value, default):
        m = re.match(r"^\s*(\d{1,2}):?(\d{2})\s*$", str(value or ""))
        if not m:
            return default
        hh, mm = int(m.group(1)), int(m.group(2))
        if hh > 23 or mm > 59:
            return default
        return "%02d:%02d" % (hh, mm)

    def quiet_hours_active(self, now=None):
        """Тихие часы режима напоминания: попадает ли время в интервал [quiet_start, quiet_end)."""
        rem = self.modes_snapshot().get("reminder") or {}
        qs = rem.get("quiet_start") or "23:00"
        qe = rem.get("quiet_end") or "08:00"
        if qs == qe:
            return False
        try:
            sh, sm = [int(x) for x in qs.split(":")]
            eh, em = [int(x) for x in qe.split(":")]
        except Exception:
            return False
        t = now if now is not None else time.localtime()
        cur = t.tm_hour * 60 + t.tm_min
        a = sh * 60 + sm
        b = eh * 60 + em
        if a < b:
            return a <= cur < b
        return cur >= a or cur < b

    def modes_snapshot(self):
        m = self._modes_cfg()
        pol = m.get("politeness") if isinstance(m.get("politeness"), dict) else {}
        rem = m.get("reminder") if isinstance(m.get("reminder"), dict) else {}
        vl = m.get("voice_lock") if isinstance(m.get("voice_lock"), dict) else {}
        mp = m.get("multi_people") if isinstance(m.get("multi_people"), dict) else {}
        sl = m.get("silent") if isinstance(m.get("silent"), dict) else {}
        nm = m.get("night_mode") if isinstance(m.get("night_mode"), dict) else {}
        try:
            idle_minutes = int(rem.get("idle_minutes", 10))
        except (TypeError, ValueError):
            idle_minutes = 10
        idle_minutes = max(1, min(720, idle_minutes))
        allowed = []
        if isinstance(mp.get("allowed"), list):
            for x in mp.get("allowed"):
                nmbr = str(x).strip()
                if nmbr and nmbr not in allowed:
                    allowed.append(nmbr)
        return {
            "politeness": {"enabled": bool(pol.get("enabled", False))},
            "reminder": {
                "enabled": bool(rem.get("enabled", False)),
                "idle_minutes": idle_minutes,
                "randomize": bool(rem.get("randomize", False)),
                "quiet_start": self._norm_hhmm(rem.get("quiet_start"), "23:00"),
                "quiet_end": self._norm_hhmm(rem.get("quiet_end"), "08:00"),
            },
            "silent": {"enabled": bool(sl.get("enabled", False))},
            "night_mode": {"enabled": bool(nm.get("enabled", False))},
            "voice_lock": {"enabled": bool(vl.get("enabled", True))},
            "multi_people": {"enabled": bool(mp.get("enabled", False)), "allowed": allowed},
        }

    def set_modes(self, data):
        """Обновляет настройки режимов и сохраняет их в config.json (раздел modes)."""
        snap = self.modes_snapshot()
        if isinstance(data, dict):
            pol = data.get("politeness")
            if isinstance(pol, dict) and "enabled" in pol:
                snap["politeness"]["enabled"] = bool(pol.get("enabled"))
            rem = data.get("reminder")
            if isinstance(rem, dict):
                if "enabled" in rem:
                    snap["reminder"]["enabled"] = bool(rem.get("enabled"))
                if "idle_minutes" in rem:
                    try:
                        snap["reminder"]["idle_minutes"] = max(1, min(720, int(rem.get("idle_minutes"))))
                    except (TypeError, ValueError):
                        pass
                if "randomize" in rem:
                    snap["reminder"]["randomize"] = bool(rem.get("randomize"))
                if "quiet_start" in rem:
                    snap["reminder"]["quiet_start"] = self._norm_hhmm(rem.get("quiet_start"), snap["reminder"]["quiet_start"])
                if "quiet_end" in rem:
                    snap["reminder"]["quiet_end"] = self._norm_hhmm(rem.get("quiet_end"), snap["reminder"]["quiet_end"])
            sl = data.get("silent")
            if isinstance(sl, dict) and "enabled" in sl:
                snap["silent"]["enabled"] = bool(sl.get("enabled"))
            nmode = data.get("night_mode")
            if isinstance(nmode, dict) and "enabled" in nmode:
                snap["night_mode"]["enabled"] = bool(nmode.get("enabled"))
            if isinstance(data.get("phrases"), dict):
                cur = self.phrases.custom_snapshot()
                for k, v in data["phrases"].items():
                    if isinstance(v, str):
                        items = [x.strip() for x in re.split(r"[\r\n;]+", v) if x.strip()]
                    elif isinstance(v, list):
                        items = [str(x).strip() for x in v if str(x).strip()]
                    else:
                        continue
                    if items:
                        cur[str(k)] = items[:30]
                    else:
                        cur.pop(str(k), None)
                self.phrases.set_custom(cur)
            vl = data.get("voice_lock")
            if isinstance(vl, dict) and "enabled" in vl:
                snap["voice_lock"]["enabled"] = bool(vl.get("enabled"))
            mp = data.get("multi_people")
            if isinstance(mp, dict):
                if "enabled" in mp:
                    snap["multi_people"]["enabled"] = bool(mp.get("enabled"))
                if isinstance(mp.get("allowed"), list):
                    names = []
                    for x in mp.get("allowed"):
                        nm = str(x).strip()
                        if nm and nm not in names:
                            names.append(nm)
                    snap["multi_people"]["allowed"] = names[:20]
        cfg_modes = dict(snap)
        custom_phrases = self.phrases.custom_snapshot()
        if custom_phrases:
            cfg_modes["custom_phrases"] = custom_phrases
        self.cfg["modes"] = cfg_modes
        self._prune_unknown_log()
        try:
            path = os.path.join(ROOT, "config.json")
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            cfg["modes"] = cfg_modes
            with open(path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            log.exception("Не удалось сохранить режимы в config.json")
        log.info("Режимы: вежливость=%s, напоминание=%s (%d мин, случайно=%s, тихие часы %s-%s), тишина=%s, ночной=%s, "
                 "голосовой фильтр=%s, несколько человек=%s (%s)",
                 snap["politeness"]["enabled"], snap["reminder"]["enabled"], snap["reminder"]["idle_minutes"],
                 snap["reminder"]["randomize"], snap["reminder"]["quiet_start"], snap["reminder"]["quiet_end"],
                 snap["silent"]["enabled"], snap["night_mode"]["enabled"],
                 snap["voice_lock"]["enabled"], snap["multi_people"]["enabled"], ", ".join(snap["multi_people"]["allowed"]))
        return snap

    def mode_enabled(self, name):
        return bool(self.modes_snapshot().get(name, {}).get("enabled"))

    def night_mode_enabled(self):
        return self.mode_enabled("night_mode")

    def _night_short(self, reply):
        """Ночной режим: короткий вариант ответа — первое предложение (не длиннее 160 символов)."""
        if not reply or not self.night_mode_enabled():
            return reply
        m = re.match(r"\s*(.+?[.!?])(?:\s|$)", reply)
        short = m.group(1).strip() if m else reply.strip()
        if len(short) > 160:
            short = short[:157].rstrip(" ,;:") + "…"
        return short

    def note_silent(self, text, source="ESP32"):
        """Режим «Тишина / Не беспокоить»: запрос не выполняется и не озвучивается, только запись в монитор."""
        eid = self.monitor.begin(source, text, text)
        self.monitor.finish(eid, reply="", actions=[], ignored=True)
        self.monitor.update(eid, stage="Пропущен: режим «Тишина»")
        log.info("Режим «Тишина»: пропущен запрос %r", text)

    def train_sound(self, kind, seconds=4.0):
        """Записывает образец кашля/чихания с микрофона ПК; на время записи приём звука приостановлен."""
        self.cough_training = True
        try:
            return self.cough_train.train_from_mic(kind, seconds)
        finally:
            self.cough_training = False

    def politeness_text_reply(self, text):
        """Ответ на вежливую фразу («спасибо», «извините», «спокойной ночи»...) в режиме вежливости."""
        if not self.mode_enabled("politeness"):
            return None
        if self.qa_enabled and self.qa.lookup(text) is not None:
            return None
        t = text or ""
        has, rest = self.split_wake(t)
        if has and rest.strip():
            t = rest
        kind = match_polite_text(t)
        if kind:
            reply = self.phrases.polite(kind)
            if reply:
                log.info("Режим вежливости: «%s» → %s", (text or "").strip(), reply)
            return self._night_short(reply) or None
        skind = detect_sound_text(t)
        if skind:
            reply = self.phrases.event(skind)
            if reply:
                log.info("Режим вежливости: «%s» → %s", (text or "").strip(), reply)
            return self._night_short(reply) or None
        return None

    def polite_sound_text_event(self, text):
        """Кашель/чихание, распознанные ASR как «апчхи», «кх» и т.п. → 'sneeze'|'cough'|None."""
        if not self.mode_enabled("politeness"):
            return None
        t = text or ""
        has, rest = self.split_wake(t)
        if has and rest.strip():
            t = rest
        return detect_sound_text(t)

    def sound_event_reply(self, kind, source="ESP32"):
        """Ответ Евы на звуковое событие (кашель, чихание, смех, зевота, свист, «хм») в режиме вежливости."""
        labels = {"cough": "кашель", "sneeze": "чихание", "laugh": "смех", "hmm": "хм",
                  "yawn": "зевота", "whistle": "свист"}
        if kind not in labels:
            return None
        if not self.mode_enabled("politeness"):
            return None
        reply = self.phrases.event(kind)
        if not reply:
            return None
        reply = self._night_short(reply)
        label = labels[kind]
        eid = self.monitor.begin(source, "(" + label + ")", "(" + label + ")")
        self.monitor.update(eid, status="thinking", stage="Режим вежливости")
        self.monitor.finish(eid, reply, [])
        self.last_activity = time.time()
        log.info("Режим вежливости: %s → %s", label, reply)
        return reply

    def reminder_phrase(self, source="напоминание"):
        """Фраза напоминания о себе для режима напоминания (пишется в монитор)."""
        if not self.mode_enabled("reminder"):
            return None
        reply = self.phrases.reminder()
        if not reply:
            return None
        eid = self.monitor.begin(source, "напоминание", "напоминание")
        self.monitor.update(eid, status="thinking", stage="Режим напоминания")
        self.monitor.finish(eid, reply, [])
        self.last_activity = time.time()
        return reply

    # ---------- Управление компьютером: громкость, яркость, Bluetooth, параметры, «Пуск», поиск ----------

    PC_VOLUME_STEP = 10
    PC_BRIGHTNESS_STEP = 10

    _SETTINGS_WORDS = (
        ("update", ("обновлен", "windows update")),
        ("defaultapps", ("по умолчанию",)),
        ("bluetooth", ("блютуз", "блютус", "блюпуп", "bluetooth")),
        ("wifi", ("вай фай", "вайфай", "wi fi", "wifi", "wi-fi", "беспроводн")),
        ("display", ("экран", "диспле", "яркост", "разрешен", "монитор")),
        ("sound", ("звук", "громкост", "динамик", "аудио", "наушник", "микрофон")),
        ("camera", ("камер", "веб")),
        ("network", ("сет", "интернет")),
        ("apps", ("приложени", "программ")),
        ("power", ("электропитан", "питани", "спящ")),
        ("personalization", ("персонализац", "обои", "фон", "тема", "оформлен")),
        ("privacy", ("приватност", "конфиденциальн")),
        ("time", ("дат", "врем")),
        ("language", ("язык", "раскладк")),
        ("mouse", ("мыш", "тачпад")),
        ("keyboard", ("клавиатур", "ввод")),
        ("storage", ("хранилищ", "память", "диск")),
        ("about", ("о системе", "о компьютере", "сведения")),
        ("notifications", ("уведомлен",)),
        ("startup", ("автозагрузк", "автозапуск")),
        ("security", ("безопасност", "защитник", "антивирус")),
        ("accounts", ("учетн", "учетка", "аккаунт")),
        ("taskbar", ("панель задач",)),
    )
    _START_WORDS = (
        ("documents", ("документ",)),
        ("downloads", ("загрузк",)),
        ("pictures", ("изображени", "картинк", "фотограф")),
        ("music", ("музык",)),
        ("videos", ("видео",)),
        ("desktop", ("рабочий стол",)),
        ("recycle", ("корзин",)),
        ("control", ("панель управления",)),
        ("computer", ("этот компьютер", "мой компьютер", "проводник")),
        ("programs", ("программ", "приложени", "приложения")),
        ("run", ("выполнить",)),
        ("recent", ("недавн",)),
        ("fonts", ("шрифт",)),
        ("user", ("пользовател",)),
        ("startup", ("автозагрузк",)),
        ("network", ("сеть", "сетевое окружение")),
    )

    def _norm_pc_text(self, text):
        t = (text or "").strip().lower().replace("ё", "е")
        t = re.sub(r"[«»\"'`„“”()]", " ", t)
        t = re.sub(r"[.,!?;:—–\-…]+", " ", t)
        t = re.sub(r"\s+", " ", t).strip()
        has, rest = self.split_wake(t)
        if has and rest.strip():
            t = rest
        t = re.sub(r"^(?:алиса|алисе|алеса|елиса|ариса)\s+", "", t).strip()
        return t

    _NUM_PREFIXES = (
        ("одиннадцат", 11), ("двенадцат", 12), ("тринадцат", 13), ("четырнадцат", 14),
        ("пятнадцат", 15), ("шестнадцат", 16), ("семнадцат", 17), ("восемнадцат", 18),
        ("девятнадцат", 19), ("двадцат", 20), ("тридцат", 30),
        ("пятьдесят", 50), ("пятидесят", 50), ("шестьдесят", 60), ("шестидесят", 60),
        ("семьдесят", 70), ("семидесят", 70), ("восемьдесят", 80), ("восьмидесят", 80),
        ("девяност", 90), ("сорок", 40),
        ("перв", 1), ("втор", 2), ("трет", 3), ("четверт", 4), ("пят", 5), ("шест", 6),
        ("седьм", 7), ("восьм", 8), ("девят", 9), ("десят", 10),
        ("один", 1), ("одн", 1), ("два", 2), ("две", 2), ("двух", 2), ("три", 3), ("трех", 3),
        ("четыр", 4), ("семь", 7), ("семи", 7),
    )

    _NUM_EXACT = {
        "сто": 100, "ста": 100, "сотня": 100, "сотни": 100, "сотый": 100, "сотая": 100,
        "сотое": 100, "сотого": 100, "сотом": 100, "сотую": 100,
    }

    _NUM_STOP = {
        "пожалуйста", "из", "списка", "непонятных", "непонятные", "непонятный", "непонятного",
        "удали", "удалить", "убери", "убрать", "сотри", "стереть", "удалите", "убирай",
        "вопрос", "вопросы", "номер", "номером", "по", "и", "а", "под",
    }

    def _ru_number_value(self, token):
        """Числовое значение русского слова-числительного (один/первый/двадцать один) или цифры."""
        if token.isdigit():
            return int(token)
        v = self._NUM_EXACT.get(token)
        if v is not None:
            return v
        for pref, val in self._NUM_PREFIXES:
            if token.startswith(pref):
                return val
        return None

    def _delete_unknown_by_number(self, tn):
        """Голосовое удаление непонятного вопроса по номеру: «удали вопрос номер один», «удали первый вопрос», «удали вопрос 3»."""
        if not re.search(r"\b(?:удали|удалить|убери|убрать|сотри|стереть|удалите|убирай)\b", tn):
            return None
        if not re.search(r"вопрос|непонятн", tn):
            return None
        if re.search(r"\bвсе\b", tn):
            n = len(self.unknown.list())
            if n <= 0:
                return "Список непонятных вопросов уже пуст."
            self.unknown.clear()
            return "Очистила список непонятных вопросов: удалено %d." % n
        total = 0
        found = False
        for tok in tn.split():
            if tok in self._NUM_STOP:
                continue
            v = self._ru_number_value(tok)
            if v is not None:
                total += v
                found = True
        if not found:
            return "Назовите номер вопроса, например: «удали вопрос номер один» или «удали первый вопрос»."
        items = self.unknown.list()
        if not items:
            return "Список непонятных вопросов пуст."
        if total <= 0 or total > len(items):
            return "Нет вопроса номер %d: в списке всего %d." % (total, len(items))
        it = items[total - 1]
        q = str(it.get("question") or "")
        if len(q) > 80:
            q = q[:77] + "…"
        self.unknown.remove(it.get("id"))
        return "Удалила вопрос номер %d: «%s»." % (total, q)

    def _pc_reply(self, reply):
        return {"reply": reply, "actions": [], "ignored": False}

    def _pc_delayed(self, reply, fn, delay=2.0):
        def _run():
            time.sleep(delay)
            try:
                fn()
            except Exception:
                log.exception("Не удалось выполнить действие компьютера")
        threading.Thread(target=_run, daemon=True).start()
        return self._pc_reply(reply)

    def _bt_hint(self):
        bt = self.cfg.get("bluetooth")
        if isinstance(bt, dict):
            return str(bt.get("headphones") or "")
        return ""

    def _settings_topic(self, topic):
        t = (topic or "").lower().replace("ё", "е")
        for key, words in self._SETTINGS_WORDS:
            for w in words:
                if w in t:
                    return key
        return ""

    def _start_section(self, target):
        t = (target or "").lower().replace("ё", "е").strip()
        if not t:
            return ""
        for key, words in self._START_WORDS:
            for w in words:
                if w in t:
                    return key
        return ""

    def _pc_command(self, text):
        """Голосовые команды управления компьютером (выполняются сразу, без нейросети)."""
        t = self._norm_pc_text(text)
        if not t:
            return None
        try:
            from . import pc_ctl
        except Exception:
            log.exception("Модуль управления компьютером недоступен")
            return None

        # --- Bluetooth-наушники ---
        bt_words = r"(?:блютуз|блютус|блюпуп|bluetooth|наушник\w*|наушн\w*|гарнитур\w*|headset|headphone\w*)"
        if re.search(r"(?:отключи|отключить|выключи|выключить|разъедини|разъединить|отсоедини|отсоединить|разорви|разорвать|отруби)", t) and re.search(bt_words, t) and not re.search(r"(?:звук|громкост)", t):
            try:
                ok, msg = pc_ctl.bluetooth_disconnect(self._bt_hint())
            except Exception as exc:
                msg = "Не получилось отключить Bluetooth-наушники: %s." % exc
            return self._pc_reply(msg)
        if re.search(r"(?:подключи|подключить|включи|включить|соедини|соединить|подсоедини|присоедини|подключись|соединись)", t) and re.search(bt_words, t):
            try:
                ok, msg = pc_ctl.bluetooth_connect(self._bt_hint())
            except Exception as exc:
                msg = "Не получилось подключить Bluetooth-наушники: %s." % exc
            return self._pc_reply(msg)

        # --- Громкость ---
        m = re.search(r"(?:громкость|звук)\s+(?:(?:на|до)\s+)?(\d{1,3})(?:\s*(?:%|процент\w*))?(?:\s|$)", t)
        if m:
            try:
                val = pc_ctl.volume_set(min(100, int(m.group(1))))
                return self._pc_reply("Громкость %d%%." % val)
            except Exception as exc:
                return self._pc_reply("Не получилось изменить громкость: %s." % exc)
        if re.search(r"(?:^|\s)(?:выключи|отключи|убери|выключить|отключить)\s+(?:звук|громкость)(?:\s|$)|(?:^|\s)без\s+звука(?:\s|$)", t):
            try:
                pc_ctl.mute_set(True)
                return self._pc_reply("Звук выключен.")
            except Exception as exc:
                return self._pc_reply("Не получилось выключить звук: %s." % exc)
        if re.search(r"(?:^|\s)(?:включи|верни|включить)\s+(?:звук|громкость)(?:\s|$)|(?:^|\s)со\s+звуком(?:\s|$)", t):
            try:
                pc_ctl.mute_set(False)
                return self._pc_reply("Звук включён.")
            except Exception as exc:
                return self._pc_reply("Не получилось включить звук: %s." % exc)
        up_re = (r"(?:^|\s)(?:ева\s+)?(?:сделай\s+|сделать\s+|давай\s+|чуть\s+|немного\s+)?(?:по)?громче(?:\s|$)"
                 r"|(?:^|\s)(?:прибавь|увеличь|добавь|подними|усиль)(?:\s+(?:немного|чуть|пожалуйста))*\s+(?:звук|громкост\w*)(?:\s|$)"
                 r"|(?:^|\s)(?:звук|громкость)\s+(?:чуть\s+|немного\s+)?(?:по)?громче(?:\s|$)"
                 r"|(?:^|\s)(?:звук|громкость)\s+(?:выше|сильнее|больше|побольше)(?:\s|$)")
        down_re = (r"(?:^|\s)(?:ева\s+)?(?:сделай\s+|сделать\s+|давай\s+|чуть\s+|немного\s+)?(?:по)?тише(?:\s|$)"
                   r"|(?:^|\s)(?:убавь|уменьши|сбавь|снизь|убери)(?:\s+(?:немного|чуть|пожалуйста))*\s+(?:звук|громкост\w*)(?:\s|$)"
                   r"|(?:^|\s)(?:звук|громкость)\s+(?:чуть\s+|немного\s+)?(?:по)?тише(?:\s|$)"
                   r"|(?:^|\s)(?:звук|громкость)\s+(?:ниже|слабее|меньше|поменьше)(?:\s|$)")
        if re.search(up_re, t):
            try:
                cur, _ = pc_ctl.volume_get()
                if cur >= 100:
                    return self._pc_reply("Громкость уже максимальная — 100%.")
                val = pc_ctl.volume_step(self.PC_VOLUME_STEP)
                return self._pc_reply("Сделала громче. Громкость %d%%." % val)
            except Exception as exc:
                return self._pc_reply("Не получилось изменить громкость: %s." % exc)
        if re.search(down_re, t):
            try:
                cur, _ = pc_ctl.volume_get()
                if cur <= 0:
                    return self._pc_reply("Громкость уже на минимуме — 0%.")
                val = pc_ctl.volume_step(-self.PC_VOLUME_STEP)
                return self._pc_reply("Сделала тише. Громкость %d%%." % val)
            except Exception as exc:
                return self._pc_reply("Не получилось изменить громкость: %s." % exc)
        if re.search(r"(?:^|\s)(?:какая|какой|каков|каково)\s+(?:сейчас\s+)?(?:громкость|уровень\s+(?:громкости|звука))|(?:^|\s)(?:скажи|узнай)\s+(?:громкость|уровень\s+(?:громкости|звука))", t):
            try:
                val, muted = pc_ctl.volume_get()
                return self._pc_reply("Громкость %d%%%s." % (val, " (звук выключен)" if muted else ""))
            except Exception as exc:
                return self._pc_reply("Не получилось узнать громкость: %s." % exc)

        # --- Яркость ---
        m = re.search(r"яркость\s+(?:(?:на|до)\s+)?(\d{1,3})(?:\s*(?:%|процент\w*))?(?:\s|$)", t)
        if m:
            try:
                val = pc_ctl.brightness_set(min(100, int(m.group(1))))
                return self._pc_reply("Яркость %d%%." % val)
            except Exception as exc:
                return self._pc_reply("Не получилось изменить яркость монитора: %s." % exc)
        if re.search(r"(?:^|\s)(?:сделай\s+|давай\s+|чуть\s+|немного\s+)?(?:по)?ярче(?:\s|$)|(?:^|\s)(?:прибавь|увеличь|добавь|подними)\s+(?:яркость|экран)(?:\s|$)|(?:^|\s)яркость\s+(?:выше|ярче|сильнее|больше)(?:\s|$)", t):
            try:
                cur = pc_ctl.brightness_get()
                if cur >= 100:
                    return self._pc_reply("Яркость уже максимальная — 100%.")
                val = pc_ctl.brightness_step(self.PC_BRIGHTNESS_STEP)
                return self._pc_reply("Сделала ярче. Яркость %d%%." % val)
            except Exception as exc:
                return self._pc_reply("Не получилось изменить яркость монитора: %s." % exc)
        if re.search(r"(?:^|\s)(?:сделай\s+|давай\s+|чуть\s+|немного\s+)?(?:по)?темнее(?:\s|$)|(?:^|\s)(?:убавь|уменьши|сбавь|снизь)\s+(?:яркость|экран)(?:\s|$)|(?:^|\s)яркость\s+(?:ниже|темнее|меньше)(?:\s|$)", t):
            try:
                cur = pc_ctl.brightness_get()
                if cur <= 0:
                    return self._pc_reply("Яркость уже на минимуме — 0%.")
                val = pc_ctl.brightness_step(-self.PC_BRIGHTNESS_STEP)
                return self._pc_reply("Сделала темнее. Яркость %d%%." % val)
            except Exception as exc:
                return self._pc_reply("Не получилось изменить яркость монитора: %s." % exc)
        if re.search(r"(?:^|\s)(?:какая|какой|каков|каково)\s+(?:сейчас\s+)?яркость|(?:^|\s)(?:скажи|узнай)\s+(?:яркость|уровень\s+яркости)", t):
            try:
                return self._pc_reply("Яркость %d%%." % pc_ctl.brightness_get())
            except Exception as exc:
                return self._pc_reply("Не получилось узнать яркость монитора: %s." % exc)

        # --- Окна, программы, панель задач ---
        if re.fullmatch(r"(?:закрой|закрыть|закрой-ка)\s+(?:активное\s+|текущее\s+)?окно(?:\s+пожалуйста)?", t):
            try:
                ok, title = pc_ctl.close_foreground_window()
            except Exception as exc:
                ok, title = False, str(exc)
            if ok:
                return self._pc_reply("Закрываю окно «%s»." % title)
            return self._pc_reply("Не могу закрыть окно: %s." % title)
        if re.fullmatch(r"(?:сверни|свернуть|минимизируй)\s+(?:все\s+)?окна(?:\s+пожалуйста)?|покажи\s+рабочий\s+стол|свернуть\s+всё", t):
            pc_ctl.show_desktop()
            return self._pc_reply("Сворачиваю все окна.")
        if re.fullmatch(r"(?:сверни|свернуть|минимизируй)\s+(?:окно|его|это)(?:\s+пожалуйста)?", t):
            title = pc_ctl.minimize_foreground()
            return self._pc_reply(("Сворачиваю окно «%s»." % title) if title else "Активное окно не найдено.")
        if re.fullmatch(r"(?:разверни|развернуть|максимизируй)\s+(?:окно|его|это)(?:\s+пожалуйста)?", t):
            title = pc_ctl.maximize_foreground()
            return self._pc_reply(("Разворачиваю окно «%s»." % title) if title else "Активное окно не найдено.")
        m = re.match(r"(?:переключись\s+на|активируй|открой\s+окно|покажи\s+окно)\s+(.+)$", t)
        if m:
            title = pc_ctl.activate_window(m.group(1).strip())
            return self._pc_reply(("Переключаюсь на окно «%s»." % title) if title else "Окно не найдено.")
        m = re.match(r"(?:закрой|закрыть|закройте|закрывай|закрой-ка)\s+(.+)$", t)
        if m:
            target = m.group(1).strip()
            try:
                closed = pc_ctl.close_windows(target)
            except Exception:
                log.exception("Ошибка закрытия окна %r", target)
                closed = []
            if closed:
                return self._pc_reply("Закрываю: %s." % ", ".join("«%s»" % x for x in closed[:4]))
            return self._pc_reply("Не нашла открытых окон «%s»." % target)
        if re.search(r"(?:открой|открыть|запусти|покажи|вызови)\s+диспетчер\s+устройств", t):
            pc_ctl.open_device_manager()
            return self._pc_reply("Открываю диспетчер устройств.")
        if re.search(r"(?:открой|открыть|запусти|покажи|вызови)\s+(?:диспетчер\s+задач|диспетчер)", t):
            pc_ctl.open_task_manager()
            return self._pc_reply("Открываю диспетчер задач.")
        if re.search(r"(?:открой|открыть|покажи|показать|запусти)\s+(?:устройств\w*|подключенн\w*\s+устройств\w*)", t):
            pc_ctl.open_settings("bluetooth")
            return self._pc_reply("Открываю параметры: Bluetooth и другие устройства.")
        if re.search(r"(?:добавь|закрепи|прикрепи|вынеси|поставь|положи|верни)", t) and re.search(r"панел\w*\s+задач", t) and re.search(r"громкост|регулятор|микшер", t):
            try:
                ok, msg = pc_ctl.add_volume_icon_to_taskbar()
            except Exception as exc:
                ok, msg = False, "Не получилось добавить иконку громкости: %s." % exc
            return self._pc_reply(msg)

        # --- Питание и блокировка ---
        if re.fullmatch(r"(?:заблокируй|заблокировать|запри|блокировка|заблокируй-ка)(?:\s+(?:компьютер|пк|экран))?(?:\s+пожалуйста)?", t):
            try:
                pc_ctl.lock_workstation()
                return self._pc_reply("Блокирую компьютер.")
            except Exception as exc:
                return self._pc_reply("Не получилось заблокировать компьютер: %s." % exc)
        if re.fullmatch(r"(?:спящий режим|режим сна|переведи в сон|переведи в спящий режим|перейди в спящий режим|усни|засни|спать|сон)(?:\s+пожалуйста)?", t):
            return self._pc_delayed("Перевожу компьютер в спящий режим.", pc_ctl.sleep_pc, 1.5)
        if re.fullmatch(r"(?:перезагрузить|перезагрузка|перезагрузи|ребутни|ребутнуть)(?:\s+(?:компьютер|пк|систему))?(?:\s+пожалуйста)?", t) or re.fullmatch(r"перезагрузка (?:компьютера|пк|системы)", t):
            return self._pc_delayed("Перезагружаю компьютер.", pc_ctl.restart_pc, 2.5)
        if re.fullmatch(r"(?:выключи|отключи|выключить|отключить|заверши работу)\s+(?:компьютер|пк|систему)(?:\s+пожалуйста)?", t) or re.fullmatch(r"(?:выключение|отключение)\s+(?:компьютера|пк|системы)", t):
            return self._pc_delayed("Выключаю компьютер. До встречи!", pc_ctl.shutdown_pc, 2.5)

        # --- Параметры Windows ---
        m = re.match(r"(?:открой|открыть|покажи|показать|запусти|выведи|открывай|зайди в|перейди в)\s+(?:раздел\s+|окно\s+|вкладку\s+)?(?:параметр\w*|настройк\w*)(?:\s+(?:windows|виндовс|системы|пк|компьютера))?(?:\s+(.+))?$", t)
        if m:
            topic = (m.group(1) or "").strip()
            page = self._settings_topic(topic) if topic else ""
            try:
                title = pc_ctl.open_settings(page)
                return self._pc_reply("Открываю параметры: %s." % title)
            except Exception as exc:
                return self._pc_reply("Не получилось открыть параметры: %s." % exc)

        # --- Поиск Windows ---
        m = re.match(r"(?:найди|поищи|поиск)\s+(?:в\s+)?(?:пуске|меню пуск|поиске windows)\s+(.+)$", t)
        if m:
            q = m.group(1).strip()
            try:
                pc_ctl.open_windows_search(q)
                return self._pc_reply("Открываю поиск Windows: %s." % q)
            except Exception as exc:
                return self._pc_reply("Не получилось открыть поиск Windows: %s." % exc)
        if re.fullmatch(r"(?:открой|открыть|покажи|показать|запусти|вызови|открывай)\s+(?:поиск|поиск windows|строку поиска)(?:\s+windows)?(?:\s+пожалуйста)?", t):
            try:
                pc_ctl.open_windows_search("")
                return self._pc_reply("Открываю поиск Windows.")
            except Exception as exc:
                return self._pc_reply("Не получилось открыть поиск Windows: %s." % exc)

        # --- Поиск в браузере ---
        m = re.match(r"(?:найди|поищи|поиск|поискать|открой|загугли|погугли)\s+в\s+(браузере|яндексе|гугле|yandex|google)\s+(.+)$", t)
        if m:
            where = m.group(1)
            q = m.group(2).strip()
            engine = "google" if where in ("гугле", "google") else "yandex"
            try:
                pc_ctl.open_browser_search(q, engine)
                return self._pc_reply("Ищу в браузере: %s." % q)
            except Exception as exc:
                return self._pc_reply("Не получилось открыть поиск в браузере: %s." % exc)

        # --- Меню «Пуск» ---
        if re.fullmatch(
            r"(?:открой|открыть|покажи|показать|нажми|нажать|открывай|вызови|зайди|зайти|заходи|перейди|перейти|иди)"
            r"(?:\s+(?:в|во|на))?(?:\s+(?:кнопку|меню))?\s+(?:пуск|меню пуск|кнопка пуск)(?:\s+пожалуйста)?",
            t,
        ):
            try:
                pc_ctl.open_start_menu()
                return self._pc_reply("Открываю меню «Пуск».")
            except Exception as exc:
                return self._pc_reply("Не получилось открыть меню «Пуск»: %s." % exc)
        m = re.match(r"(?:открой|открыть|покажи|показать|запусти|выведи|открывай|зайди в|перейди в)\s+(?:раздел\s+|папку\s+|окно\s+|вкладку\s+)?(?:из\s+)?(?:кнопк\w*\s+пуск\s+)?(.+)$", t)
        if m:
            target = m.group(1).strip()
            sec = self._start_section(target)
            if sec:
                try:
                    title = pc_ctl.open_start_section(sec)
                    return self._pc_reply("Открываю: %s." % title)
                except Exception as exc:
                    return self._pc_reply("Не получилось открыть «%s»: %s" % (target, exc))

        # --- Нажать кнопку в активном или указанном окне (UI Automation) ---
        m = re.fullmatch(r"(?:нажми|нажать|нажимай|нажму|жми|надави)\s+(?:(?:на|по)\s+)?(.+)", t)
        if m:
            rest = m.group(1).strip()
            win = ""
            mw = re.search(r"\s+в\s+(?:окне|окошке|программе)\s+(.+)$", rest)
            if mw:
                win = mw.group(1).strip()
                rest = rest[:mw.start()].strip()
            rest = re.sub(r"^(?:кнопку|кнопка|кнопочку|кнопке|кнопочка|пункт|вкладку|вкладка)\s+", "", rest).strip()
            rest = rest.strip(" .,!?:;")
            if rest and len(rest) >= 2 and rest not in ("пожалуйста",):
                try:
                    from . import uia
                    ok, res = uia.click_button(rest, win)
                except Exception as exc:
                    log.exception("Ошибка UI Automation при нажатии кнопки %r", rest)
                    ok, res = False, "ошибка UI Automation: %s" % exc
                if ok:
                    nm = (res.get("name") if isinstance(res, dict) else "") or rest
                    w = (res.get("window") if isinstance(res, dict) else "") or win
                    method = (res.get("method") if isinstance(res, dict) else "") or ""
                    log.info("Кнопка нажата голосом: «%s» в окне «%s» (%s)", nm, w, method)
                    return self._pc_reply("Нажимаю кнопку «%s»%s." % (nm, (" в окне «%s»" % w) if w else ""))
                # встроенные кнопки панели Евы (очистить монитор, перегрузить сервер, режимы и т. п.)
                if not win:
                    uic = self._parse_ui_click(text)
                    if uic:
                        btn_id, bname = uic
                        self.ui_click_seq += 1
                        self.ui_click = {"id": btn_id, "name": bname, "seq": self.ui_click_seq,
                                         "token": str(time.time()), "time": time.strftime("%H:%M:%S")}
                        return self._pc_reply("Нажимаю кнопку «%s»." % bname)
                log.info("UI Automation: кнопка «%s» не нажата: %s", rest, res)
                return self._pc_reply("Не нашла кнопку «%s» (%s)." % (
                    rest, res if isinstance(res, str) and res else "в открытых окнах не найдена"))
        return None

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

    VOICE_NAMES = {
        "kseniya": ("ксения", "ксению", "ксенией", "ксении", "ксенья", "ксенью", "ксеньей"),
        "xenia": ("ксения", "ксению", "ксенией", "ксении", "зиния", "зинию", "зинией", "синия"),
        "baya": ("бая", "баю", "баей", "баи", "байя", "байю"),
        "aidar": ("айдар", "айдара", "айдару", "айдаром", "айдаре", "айдыр"),
        "eugene": ("евгений", "евгения", "евгению", "евгением", "евгении", "джин", "юджин"),
        "ru_RU-irina-medium": ("ирина", "ирину", "ириной", "ирине", "ирины"),
        "ru_RU-natasha-medium": ("наташа", "наташу", "наташей", "наташе", "наташи"),
        "ru_RU-denis-medium": ("денис", "дениса", "денису", "денисом", "денисе"),
        "ru_RU-dmitri-medium": ("дмитрий", "дмитрия", "дмитрию", "дмитрием", "дмитрии", "дима", "диму", "димой"),
        "ru_RU-ruslan-medium": ("руслан", "руслана", "руслану", "русланом", "руслане"),
    }

    def _voice_label(self, vid):
        """Название голоса по идентификатору: kseniya → «Ксения»."""
        names = {
            "kseniya": "Ксения", "xenia": "Ксения", "baya": "Бая", "aidar": "Айдар", "eugene": "Евгений",
            "ru_RU-irina-medium": "Ирина", "ru_RU-natasha-medium": "Наташа", "ru_RU-denis-medium": "Денис",
            "ru_RU-dmitri-medium": "Дмитрий", "ru_RU-ruslan-medium": "Руслан",
        }
        if vid in names:
            return names[vid]
        for g, lst in (self.tts_voices or {}).items():
            for v, label in lst:
                if v == vid:
                    nm = label.split("—")[-1].strip()
                    nm = re.sub(r"\(.*?\)", "", nm).strip()
                    return nm or vid
        return vid

    def _voice_aliases(self, vid):
        al = set(self.VOICE_NAMES.get(vid, ()))
        al.add(self._voice_label(vid).lower())
        return al

    def _voice_list_line(self):
        """Строка для голоса: «Ксения, Бая, Айдар, Евгений» (без повторов)."""
        seen, out = set(), []
        for g, lst in (self.tts_voices or {}).items():
            for v, _label in lst:
                nm = self._voice_label(v)
                key = nm.lower()
                if key in seen:
                    continue
                seen.add(key)
                out.append(nm)
        return ", ".join(out)

    def _voice_index(self, voice=None):
        out = {}
        for g, lst in (self.tts_voices or {}).items():
            for v, label in lst:
                out[v] = (g, label)
        return out

    def _find_voice_by_spoken(self, text):
        """Ищет голос из списка по названию в любой падежной форме: «айдаром», «ксению», «Баю»."""
        words = re.findall(r"[а-яa-z\-]+", (text or "").lower().replace("ё", "е"))
        for g, lst in (self.tts_voices or {}).items():
            for v, _label in lst:
                if any(w in self._voice_aliases(v) for w in words):
                    return v
        return None

    def voice_picking(self):
        return time.monotonic() < self._voice_pick_until

    def _voice_pick_prompt(self):
        ids, seen = [], set()
        for g, lst in (self.tts_voices or {}).items():
            for v, label in lst:
                nm = self._voice_label(v)
                if nm.lower() in seen:
                    continue
                seen.add(nm.lower())
                ids.append((v, nm, label, g))
        if not ids:
            return "Голоса для выбора не найдены."
        parts = []
        for v, nm, label, g in ids:
            gname = "мужской" if g == "male" else "женский"
            cur = ", текущий" if v == self.current_voice else ""
            parts.append("%s (%s%s)" % (nm, gname, cur))
        self._voice_pick_until = time.monotonic() + 60.0
        return "Доступные голоса: %s. Какой голос применить?" % "; ".join(parts)

    def voice_pick_cancel(self):
        self._voice_pick_until = 0.0

    def _apply_voice_reply(self, vid):
        """Меняет голос на vid и возвращает ответ (он озвучивается уже новым голосом)."""
        self._voice_pick_until = 0.0
        ok = self.set_voice(self._gender_of(vid), vid)
        nm = self._voice_label(vid)
        if not ok:
            return {"reply": "Не удалось применить голос %s." % nm, "actions": [], "ignored": False}
        self.ui_voice_seq += 1
        self.ui_voice = {"action": "applied", "voice": vid, "label": nm, "seq": self.ui_voice_seq,
                         "token": str(time.time()), "time": time.strftime("%H:%M:%S")}
        return {"reply": "Голос %s применён, здравствуйте!" % nm, "actions": [], "ignored": False,
                "voice_applied": True}

    def _voice_command(self, tn):
        """Голосовые команды смены голоса: «поменяй голос» → список голосов, «примени Айдар» → смена голоса."""
        t = (tn or "").strip()
        if not t:
            return None
        engine = (self.cfg["tts"].get("engine") or "").strip().lower()
        # --- запрос списка голосов ---
        if re.fullmatch(
            r"(?:(?:нажми|нажать|нажимай|жми|надави)\s+(?:на\s+|по\s+)?(?:кнопку\s+)?)?"
            r"(?:"
            r"(?:поменяй|поменять|смени|сменить|измени|изменить|выбери|выбрать)\s+голос(?:а)?(?:\s+пожалуйста)?"
            r"|(?:какие|какой|покажи|показать|назови|назвать|дай|выведи)\s+(?:у\s+тебя\s+)?(?:есть\s+|доступные\s+|сейчас\s+)?голоса?(?:\s+есть)?(?:\s+пожалуйста)?"
            r"|голоса?\s+есть(?:\s+пожалуйста)?"
            r"|список\s+голосов(?:\s+пожалуйста)?"
            r")",
            t,
        ):
            if engine != "silero":
                return {"reply": "Смена голоса доступна только на движке Silero TTS.", "actions": [], "ignored": False}
            self.ui_voice_seq += 1
            self.ui_voice = {"action": "list", "list": [self._voice_label(v) for v in self._voice_ids()],
                             "seq": self.ui_voice_seq, "token": str(time.time()), "time": time.strftime("%H:%M:%S")}
            self.ui_seq += 1
            self.ui_target = {"tab": "p-voice", "fold": "", "name": "Голос и пробуждение", "seq": self.ui_seq,
                              "time": time.strftime("%H:%M:%S")}
            return {"reply": self._voice_pick_prompt(), "actions": [], "ignored": False}
        # --- выбор голоса, пока Ева ждёт ответа «Какой голос применить?» ---
        if self.voice_picking():
            vid = self._find_voice_by_spoken(t)
            if vid:
                return self._apply_voice_reply(vid)
            if re.fullmatch(r"(?:отмена|отмени|нет|стоп|хватит|не\s+надо|оставь\s+как\s+есть|оставить\s+как\s+есть|не\s+менять|не\s+меняй)", t):
                self._voice_pick_until = 0.0
                return {"reply": "Хорошо, голос оставила прежним.", "actions": [], "ignored": False}
        # --- сразу названный голос: «поменяй голос на Айдар», «примени голос Бая», «примени Айдар» ---
        if "голос" in t or re.match(
            r"^(?:поменяй|поменять|смени|сменить|измени|изменить|поставь|поставить|включи|включить|примени|применить)\s+",
            t,
        ):
            vid = self._find_voice_by_spoken(t)
            if vid:
                if engine != "silero":
                    return {"reply": "Смена голоса доступна только на движке Silero TTS.", "actions": [], "ignored": False}
                return self._apply_voice_reply(vid)
        return None

    def _voice_ids(self):
        ids, seen = [], set()
        for g, lst in (self.tts_voices or {}).items():
            for v, _label in lst:
                nm = self._voice_label(v).lower()
                if nm in seen:
                    continue
                seen.add(nm)
                ids.append(v)
        return ids

    def _gender_of(self, vid):
        for g, lst in (self.tts_voices or {}).items():
            for v, _label in lst:
                if v == vid:
                    return g
        return "female"

    def _people_reload(self):
        self.people = People(self.people_store)

    def voice_threshold_set(self, value):
        """Порог распознавания голоса: меньше — строже (только свой голос), больше — мягче (легче узнать свой)."""
        try:
            v = float(value)
        except (TypeError, ValueError):
            return None
        v = max(0.005, min(0.10, v))
        self.people.threshold = v
        self._save_config_value("voice_filter", "threshold", v)
        log.info("Порог распознавания голоса: %.4f", v)
        return v

    def voice_threshold_reset(self):
        self.people.threshold = self.people._auto_threshold()
        self._save_config_value("voice_filter", "threshold", None)
        log.info("Порог распознавания голоса сброшен на автоматический: %.4f", self.people.threshold)
        return self.people.threshold

    ENROLL_PHRASE = "В чащах юга жил бы цитрус? Да, но фальшивый экземпляр!"
    ENROLL_VOICE_TOTAL = 3
    ENROLL_TONE_HINTS = (
        "спокойно, обычным голосом",
        "с вопросительной интонацией",
        "с радостной, весёлой интонацией",
    )
    _ENROLL_PHRASE_WORDS = ("чащ", "юг", "жил", "цитрус", "фальшив", "экземпляр")

    def _enroll_phrase_heard(self, said_text):
        """Сколько значимых слов панграммы «В чащах юга жил бы цитрус? Да, но фальшивый экземпляр!» услышано."""
        t = (said_text or "").lower().replace("ё", "е")
        t = re.sub(r"[^а-яa-z\s]", " ", t)
        t = re.sub(r"\s+", " ", t)
        if not t.strip():
            return 0
        n = 0
        for stem in self._ENROLL_PHRASE_WORDS:
            if any(w.startswith(stem) or (len(stem) >= 4 and stem in w) for w in t.split()):
                n += 1
        return n

    def people_snapshot(self):
        cur = self.people.find_by_name(self._current) if self._current else None
        left = int(max(0.0, self._enroll_until - time.monotonic()) + 0.999) if self.enrolling() else 0
        return {
            "people": self.people.list(),
            "current": (cur or {}).get("name", ""),
            "max": MAX_PEOPLE,
            "enrolling": self.enrolling(),
            "enroll_left": left,
            "enroll_for": self._enroll_for,
            "enroll_voice_taken": int(self._enroll_voice_taken),
            "enroll_voice_total": int(self.ENROLL_VOICE_TOTAL),
            "enroll_phrase": self.ENROLL_PHRASE,
            "threshold": round(self.people.threshold, 4),
        }

    def enrolling(self):
        return time.monotonic() < self._enroll_until

    def enroll_start(self, seconds=60):
        self._enroll_for = ""
        self._enroll_until = time.monotonic() + float(seconds)
        return "Давайте знакомиться! Меня зовут Ева. А как зовут вас?"

    def enroll_cancel(self):
        self._enroll_until = 0.0
        self._enroll_for = ""
        self._enroll_voice_taken = 0

    def enroll_voice_start(self, seconds=90):
        """Голосовая команда «запиши мой голос»: голос текущего человека записывается по панграмме 3 раза с разной интонацией."""
        if not self._current:
            return "Сначала скажите, как вас зовут: например, «Ева, здравствуй, я Владимир»."
        self._enroll_until = time.monotonic() + float(seconds)
        self._enroll_for = "current"
        self._enroll_voice_taken = 0
        return ("Хорошо, %s! Я запишу ваш голос по фразе. Произнесите её три раза с разной интонацией: "
                "«%s» — начнём: образец 1 из %d, %s." % (self._current, self.ENROLL_PHRASE, self.ENROLL_VOICE_TOTAL, self.ENROLL_TONE_HINTS[0]))

    def enroll_current_voice(self, pcm, sample_rate=16000, said_text=""):
        """Сохраняет образец голоса текущего человека: панграмма произносится 3 раза с разной интонацией."""
        nm = self._current or ""
        p = self.people.find_by_name(nm) if nm else None
        if p is None:
            self._enroll_until = 0.0
            self._enroll_for = ""
            return False, "Не поняла, чей голос записывать. Скажите: «Ева, здравствуй, я ваше имя»."
        step = self._enroll_voice_taken + 1
        ok, err = self.people.add_voice(p["id"], pcm, sample_rate)
        if not ok:
            self._enroll_until = time.monotonic() + 90.0
            self._enroll_for = "current"
            return False, "Голос не удалось разобрать: %s. Повторите, пожалуйста, ту же фразу ещё раз — образец %d из %d." % (
                err or "слишком тихо", max(1, min(step, self.ENROLL_VOICE_TOTAL)), self.ENROLL_VOICE_TOTAL)
        self._enroll_voice_taken += 1
        heard = ""
        if (said_text or "").strip():
            words = " ".join((said_text or "").split())
            if len(words) > 200:
                words = words[:200] + "…"
            matched = self._enroll_phrase_heard(said_text)
            if matched >= 3:
                heard = "Фразу услышала: «%s». " % words.capitalize()
            else:
                heard = ("Услышала другую фразу: «%s». Для образца голоса это подходит, но лучше произнести "
                         "фразу из подсказки. " % (words.capitalize() if words else ""))
        if self._enroll_voice_taken < self.ENROLL_VOICE_TOTAL:
            self._enroll_until = time.monotonic() + 90.0
            self._enroll_for = "current"
            hint = self.ENROLL_TONE_HINTS[self._enroll_voice_taken] if self._enroll_voice_taken < len(self.ENROLL_TONE_HINTS) else "с другой интонацией"
            return True, "%sОбразец %d из %d записан. Теперь произнесите ту же фразу %s: «%s»" % (
                heard, self._enroll_voice_taken, self.ENROLL_VOICE_TOTAL, hint, self.ENROLL_PHRASE)
        self._enroll_until = 0.0
        self._enroll_for = ""
        self._enroll_voice_taken = 0
        p2 = self.people.find_by_name(nm)
        total = len((p2 or {}).get("fp_all") or [])
        return True, "%sГолос записан, %s! Образцов: %d. Теперь я узнаю ваш голос." % (heard, p["name"], total)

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
        """Знакомство: имя названо — голос по имени запоминается, затем голос записывается по панграмме 3 раза."""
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
        self._current = nm
        self._save_current()
        if not ok:
            self._enroll_until = 0.0
            self._enroll_for = ""
            return True, "Приятно познакомиться, %s! Имя записала, но голос не удалось разобрать. Скажите «Ева, запиши мой голос», чтобы записать голос по фразе." % nm
        self._enroll_until = time.monotonic() + 90.0
        self._enroll_for = "current"
        self._enroll_voice_taken = 0
        return True, ("Приятно познакомиться, %s! Имя и голос запомнила. Теперь запишем голос по фразе: "
                      "произнесите её три раза с разной интонацией: «%s» — образец 1 из %d, %s." % (
                          nm, self.ENROLL_PHRASE, self.ENROLL_VOICE_TOTAL, self.ENROLL_TONE_HINTS[0]))

    def _save_current(self):
        try:
            self._save_config_value("people", "current", self._current or "")
        except Exception:
            log.exception("Не удалось сохранить текущего человека")

    def voice_filter_state(self):
        """Состояние голосового фильтра: активен ли и может ли реально проверять говорящего."""
        snap = self.modes_snapshot()
        vl = bool((snap.get("voice_lock") or {}).get("enabled"))
        mp = bool((snap.get("multi_people") or {}).get("enabled"))
        voiced = self._voiced_people()
        cur = self._current or ""
        cur_has = bool(cur and cur in voiced)
        allowed = []
        if mp:
            allowed = [a for a in ((snap.get("multi_people") or {}).get("allowed") or []) if a in voiced]
            capable = bool(allowed)
            mode = "multi"
        elif vl:
            allowed = [cur] if cur_has else []
            capable = cur_has
            mode = "single"
        else:
            capable = False
            mode = "off"
        active = bool(vl or mp)
        return {
            "active": active,
            "capable": capable,
            "mode": mode,
            "current": cur,
            "current_has_voice": cur_has,
            "allowed": allowed,
            "need_wake": bool(active and not capable),
            "threshold": self.people.threshold,
            "last": dict(getattr(self, "_last_voice", {}) or {}),
        }

    def filter_requires_wake(self):
        """Если фильтр включён, но голос текущего не записан — требуем слово пробуждения."""
        return bool(self.voice_filter_state().get("need_wake"))

    def identify_speaker(self, pcm, sample_rate=16000):
        name, dist = self.people.identify(pcm, sample_rate)
        self._last_voice = {"name": name or "", "dist": (round(float(dist), 4) if dist < 9 else None),
                            "who": name, "time": time.strftime("%H:%M:%S")}
        if name:
            log.info("Голос узнан: %s (расстояние %.3f, порог %.3f)", name, dist, self.people.threshold)
            snap = self.modes_snapshot()
            single_lock = bool((snap.get("voice_lock") or {}).get("enabled")) and not bool((snap.get("multi_people") or {}).get("enabled"))
            if not single_lock:
                # при голосовом фильтре говорим только с текущим человеком — сам он не меняется
                self._current = name
                self._save_current()
        return name

    def current_person_name(self):
        return self._current or ""

    def restore_current(self, name):
        self._current = name or ""

    def _voiced_people(self):
        return {p["name"] for p in self.people.list() if p.get("has_voice")}

    def speaker_allowed(self, who, cur_before=None):
        """Голосовой фильтр: можно ли выполнять команду от этого говорящего.

        voice_lock — говорить может только текущий человек; multi_people — любой из выбранных
        в режиме нескольких человек (оба режима работают только для людей с записанным голосом).
        """
        snap = self.modes_snapshot()
        voiced = self._voiced_people()
        mp = snap.get("multi_people") or {}
        vl = snap.get("voice_lock") or {}
        allowed = set()
        if mp.get("enabled"):
            allowed = {a for a in (mp.get("allowed") or []) if a in voiced}
        elif vl.get("enabled"):
            cur = cur_before if cur_before is not None else self._current
            if cur:
                allowed = {cur} & voiced
        if not allowed:
            return True, ""
        if who and who in allowed:
            return True, ""
        return False, ("чужой голос" if who else "голос не распознан")

    def note_wake_missing(self, text, source="ESP32", detail=""):
        """Фраза без слова «Ева» при включённом голосовом фильтре в режиме «Компьютер» не выполняется."""
        eid = self.monitor.begin(source, text, text)
        self.monitor.finish(eid, reply="", actions=[], ignored=True)
        stage = "Пропущен: нет слова «Ева»" + ((" (" + detail + ")") if detail else "")
        self.monitor.update(eid, stage=stage)
        log.debug("Фильтр: пропущено без слова пробуждения %r", text)

    def _prune_unknown_log(self):
        """Если голосовой фильтр работает, убираем из «непонятных» фразы, которые были пропущены фильтром (чужой голос / не распознан),
        а также совсем пустые распознавания вида «а», «.», «нет»."""
        try:
            vf = self.voice_filter_state()
            if not vf.get("capable"):
                return
            rejected = set()
            for e in self.monitor.snapshot().get("entries") or []:
                if e.get("ignored") and str(e.get("stage") or "").startswith("Пропущен: голос"):
                    rejected.add(self.unknown._norm(e.get("text") or ""))
            junk = {"а", "о", "у", "нет", "да", "ну", "э", "и", "ой", "так", "вот", "это", "что", "как", "ой-ой", "н", "ы"}
            removed = 0
            for it in self.unknown.list():
                norm = it.get("norm") or ""
                q = (it.get("question") or "").strip()
                short_junk = len([w for w in norm.split() if len(w) > 1]) == 0 or norm in junk
                if (norm and norm in rejected) or short_junk:
                    if self.unknown.remove(it.get("id")):
                        removed += 1
            if removed:
                log.info("Из непонятных вопросов убрано %d записей, пропущенных фильтром или пустых", removed)
        except Exception:
            log.debug("Ошибка чистки непонятных вопросов", exc_info=True)

    def note_voice_rejected(self, text, who, reason, source="ESP32"):
        label = reason or "чужой голос"
        if who:
            label = "%s (%s)" % (label, who)
        eid = self.monitor.begin(source, text, text)
        self.monitor.finish(eid, reply="", actions=[], ignored=True)
        self.monitor.update(eid, stage="Пропущен: " + label)
        log.info("Голосовой фильтр: пропущен запрос %r (%s)", text, label)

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
        self._save_current()
        return p["name"]

    def set_current_person(self, name):
        p = self.people.find_by_name(name)
        if p is None:
            return False
        self._current = p["name"]
        self._save_current()
        return True

    def people_remove(self, pid):
        p = self.people.find(pid)
        if p is not None and self.people.remove(pid):
            if self._current and self._current.lower() == p.get("name", "").lower():
                self._current = ""
                self._save_current()
            return True
        return False

    def people_rename(self, pid, name, aliases=None):
        p, err = self.people.update(pid, name=name, aliases=aliases)
        if err:
            return False, err
        if self._current and p and self._current.lower() == p["name"].lower():
            self._current = p["name"]
        return True, None

    @staticmethod
    def _person_forms(name):
        """Падежные формы имени для распознавания в голосовой команде: Владимир → Владимира, Оля → Олю."""
        n = (name or "").strip().lower().replace("ё", "е")
        forms = {n} if n else set()
        if not n:
            return forms
        if n.endswith(("а", "я")):
            stem = n[:-1]
            forms.update({
                stem + "ы", stem + "и", stem + "е", stem + "у", stem + "ю",
                stem + "ой", stem + "ей", stem + "ою", stem + "ею", stem + "ь",
            })
        elif n.endswith("й"):
            stem = n[:-1]
            forms.update({stem + "я", stem + "ю", stem + "ем", stem + "е", stem + "и"})
        elif n.endswith("ь"):
            stem = n[:-1]
            forms.update({stem + "я", stem + "ю", stem + "ем", stem + "е", stem + "и"})
        else:
            forms.update({n + "а", n + "у", n + "ом", n + "е", n + "ы", n + "и"})
        return forms

    def _find_person_spoken(self, text):
        """Ищет человека из списка по имени в любой падежной форме внутри фразы."""
        words = re.findall(r"[а-яa-z\-]+", (text or "").lower().replace("ё", "е"))
        for p in self.people.list():
            for nm in [p.get("name", "")] + list(p.get("aliases") or []):
                forms = self._person_forms(nm)
                if any(w in forms for w in words):
                    return p
        return None

    def _people_names_line(self):
        names = [p["name"] for p in self.people.list()]
        return ", ".join(names) if names else ""

    def _people_command(self, tn):
        """Голосовые команды раздела «Люди»: знакомство, выбор, удаление и добавление человека."""
        t = (tn or "").strip()
        if not t:
            return None
        # --- отмена знакомства ---
        if re.fullmatch(
            r"(?:(?:отмени|отменить|прекрати|прекратить|останови|остановить|заверши|завершить|стоп)\s+знакомств[оа]|"
            r"отмена\s+знакомств[ао]|хватит\s+знакомиться|не\s+надо\s+знакомиться)",
            t,
        ):
            self.enroll_cancel()
            return {"reply": "Хорошо, знакомство отменила.", "actions": [], "ignored": False}
        # --- запуск знакомства (в т.ч. голосовое нажатие кнопки) ---
        if re.fullmatch(
            r"(?:(?:нажми|нажать|нажимай|жми|надави)\s+(?:на\s+|по\s+)?(?:кнопку\s+)?)?"
            r"(?:(?:начни|начать|запусти|включи|пройди|проведи|открой|открыть|давай|давайте|хочу)\s+)?"
            r"(?:знакомство(?:\s+с\s+евой)?|знакомиться|познакомиться)",
            t,
        ) or re.fullmatch(r"(?:давай|давайте|хочу)\s+познакомимся", t):
            return {"reply": self.enroll_start(60), "actions": [], "ignored": False}
        # --- добавление человека без голоса ---
        if re.fullmatch(
            r"(?:(?:нажми|нажать|нажимай|жми)\s+(?:на\s+|по\s+)?(?:кнопку\s+)?)?"
            r"(?:добавь|добавить|заведи|создай|внеси)\s+(?:новое\s+)?(?:имя|человека|профиль)",
            t,
        ):
            return {"reply": "Скажите: «добавь имя Иван» — добавлю человека без голоса.", "actions": [], "ignored": False}
        ma = re.match(
            r"^(?:(?:нажми|нажать|нажимай|жми)\s+(?:на\s+|по\s+)?(?:кнопку\s+)?)?"
            r"(?:добавь|добавить|заведи|создай|внеси)\s+(?:новое\s+)?(?:имя|человека|профиль)\s+(.+)$",
            t,
        )
        if ma:
            raw_name = ma.group(1).strip(" .,!?")
            nm = " ".join(w.capitalize() for w in raw_name.split(" ")[:3] if w)
            p, err = self.people.add(nm)
            if err:
                return {"reply": "Не получилось добавить имя: %s." % err, "actions": [], "ignored": False}
            return {"reply": "Добавила имя %s без голоса. Чтобы записать голос, выберите его текущим и скажите «запиши мой голос»." % p["name"],
                    "actions": [], "ignored": False}
        # --- выбор текущего человека ---
        if re.fullmatch(
            r"(?:(?:нажми|нажать|нажимай|жми)\s+(?:на\s+|по\s+)?(?:кнопку\s+)?)?"
            r"(?:выбери|выбрать|выбирай|выберите|сделай\s+текущим|назначь\s+текущим|переключись\s+на|переключи\s+на|переключи)\s+"
            r"(?:имя|человека|профиль|пользователя)?",
            t,
        ):
            return {"reply": "Назовите имя, например: «выбери Владимир».", "actions": [], "ignored": False}
        ms = re.match(
            r"^(?:(?:нажми|нажать|нажимай|жми)\s+(?:на\s+|по\s+)?(?:кнопку\s+)?)?"
            r"(выбери|выбрать|выбирай|выберите|сделай\s+текущим|назначь\s+текущим|переключись\s+на|переключи\s+на|переключи|текущий)\s+(.+)$",
            t,
        )
        if ms:
            p = self._find_person_spoken(ms.group(2))
            if p and self.set_current_person(p["name"]):
                return {"reply": "Текущий человек — %s." % p["name"], "actions": [], "ignored": False}
            if ms.group(1).startswith("переключ"):
                return None
            names = self._people_names_line()
            if names:
                return {"reply": "Не нашла такого человека. В списке: %s." % names, "actions": [], "ignored": False}
            return {"reply": "Список людей пуст. Скажите «давай знакомиться», чтобы добавить себя.", "actions": [], "ignored": False}
        # --- удаление человека ---
        md = re.match(
            r"^(?:(?:нажми|нажать|нажимай|жми)\s+(?:на\s+|по\s+)?(?:кнопку\s+)?)?"
            r"(?:удали|удалить|убери|убрать|сотри|стереть)\s+(.+)$",
            t,
        )
        if md:
            raw = md.group(1).strip()
            if re.search(r"вопрос|непонятн", raw):
                return None
            was_button = t.startswith(("нажми", "нажать", "нажимай", "жми"))
            explicit = bool(re.match(r"(?:человека|человек|имя|профиль|пользователя|пользователь)\b", raw))
            raw2 = re.sub(r"^(?:человека|человек|имя|профиль|пользователя|пользователь)\s+", "", raw)
            raw2 = re.sub(r"\s+из\s+(?:списка\s+людей|списка|людей)$", "", raw2).strip()
            p = self._find_person_spoken(raw2)
            if p:
                nm = p["name"]
                ok = self.people_remove(p["id"])
                if ok:
                    reply = "Удалила человека %s из списка." % nm
                    if self._current and self._current.lower() == nm.lower():
                        reply = "Удалила человека %s из списка. Текущий человек теперь не выбран." % nm
                    return {"reply": reply, "actions": [], "ignored": False}
                return {"reply": "Не получилось удалить человека %s." % nm, "actions": [], "ignored": False}
            if explicit or was_button:
                names = self._people_names_line()
                if names:
                    return {"reply": "Не нашла такого человека. В списке: %s." % names, "actions": [], "ignored": False}
                return {"reply": "Список людей пуст.", "actions": [], "ignored": False}
        return None

    WAKE_ONLY_PHRASES = (
        "Слушаю.",
        "Я здесь.",
        "Что хотите?",
        "Да, слушаю.",
        "Привет, я вас слушаю.",
        "Да-да, я тут.",
        "Я на связи, говорите.",
        "Слушаю вас.",
        "Да, я здесь.",
    )

    def wake_ack_reply(self):
        """Короткий отклик, когда позвали просто по имени («Ева»)."""
        return random.choice(self.WAKE_ONLY_PHRASES)

    def personalize(self, reply):
        """Имя человека к озвучиваемым ответам не добавляется."""
        return reply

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
        self.last_activity = time.time()
        monitor_raw = (raw_text or raw).strip()
        called_by_name = False
        if wake_required:
            has_wake, rest = self.split_wake(raw)
            if not has_wake:
                return {"reply": "", "actions": [], "ignored": True}
            text = rest
            called_by_name = True
        else:
            has_wake, rest = self.split_wake(raw)
            if has_wake:
                called_by_name = True
                text = rest
            else:
                text = raw
            if not called_by_name and raw_text and self.split_wake(raw_text or "")[0]:
                called_by_name = True
        if not text.strip():
            # просто назвали имя «Ева» — короткий отклик (без префикса и паузы)
            phrase = self.wake_ack_reply()
            eid = self.monitor.begin(source, monitor_raw, monitor_raw)
            self.monitor.update(eid, status="done", stage="Готова слушать", reply=phrase)
            self.monitor.finish(eid, phrase)
            return {"reply": phrase, "actions": [], "ignored": False, "wake_only": True}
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
            if self.night_mode_enabled() and not out.get("voice_applied"):
                out["reply"] = self._night_short(out["reply"])
            if called_by_name and not out.get("wake_only") and not out.get("voice_applied") and not out.get("vision"):
                body = out["reply"]
                if body[:1].isupper() and (len(body) < 2 or not body[1].isupper()):
                    body = body[0].lower() + body[1:]
                out["reply"] = "Ева, " + body
                out["voice_prefix"] = "Ева,"
                out["voice_pause_s"] = 2.0
        if out.get("reply") and not out.get("ignored"):
            self._last_reply = out["reply"]
            self._last_reply_ts = time.time()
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

    _STOP_WORDS = ("стоп", "хватит", "достаточно", "замолчи", "заткнись", "отстань", "перестань", "тихо", "помолчи")

    def is_stop(self, text):
        """Слова «стоп», «хватит», «замолчи», «перестань» — остановить ответ и чтение."""
        t = (text or "").strip().lower().replace("ё", "е")
        t = re.sub(r"[^а-яa-z\s]", " ", t)
        t = re.sub(r"\s+", " ", t).strip()
        has, rest = self.split_wake(t)
        if has:
            t = rest.strip()
        if not t:
            return False
        return any(re.search(r"^(?:ева\s+)?%s(?:\s+ева)?$" % w, t) for w in self._STOP_WORDS) or bool(
            re.search(r"^(?:стоп|хватит|перестань|замолчи|помолчи)\s+(?:ева|еа|ево|евочка)?$", t))

    def find_command_action(self, text):
        """«Действия по команде»: ищет записанную пользователем команду и выполняет её действие на компьютере."""
        try:
            item = self.command_actions.find(text)
        except Exception:
            log.exception("Ошибка поиска действия по команде")
            return None
        if item is None:
            return None
        return self.run_command_action(item)

    def run_command_action(self, item):
        """Выполняет действие из «Действия по команде» и возвращает ответ Евы."""
        act = (item or {}).get("action") or {}
        atype = str(act.get("type") or "")
        target = str(act.get("target") or "")
        window = str(act.get("window") or "")
        cmd = item.get("command") or ""
        try:
            reply = self._run_action(atype, target, window)
        except Exception as exc:
            log.exception("Ошибка действия по команде %r", cmd)
            reply = "Не получилось выполнить действие «%s»: %s." % (cmd, exc)
        try:
            self.command_actions.mark_used(item.get("id"))
        except Exception:
            log.debug("Не удалось отметить использование действия", exc_info=True)
        log.info("Действие по команде %r (%s %r): %s", cmd, atype, target, reply)
        return {"reply": reply, "actions": [], "ignored": False, "command_action": item.get("id")}

    def _run_action(self, atype, target, window):
        from . import pc_ctl
        if atype == "open_start":
            pc_ctl.open_start_menu()
            return "Открываю меню «Пуск»."
        if atype == "press_button":
            from . import uia
            ok, res = uia.click_button(target, window)
            if not ok:
                return "Не получилось нажать кнопку «%s»: %s." % (target, res)
            name = (res.get("name") if isinstance(res, dict) else "") or target
            w = (res.get("window") if isinstance(res, dict) else "") or window
            return "Нажимаю кнопку «%s»%s." % (name, (" в окне «%s»" % w) if w else "")
        if atype == "open_program":
            pc_ctl.open_program(target)
            return "Открываю: %s." % target
        if atype == "open_url":
            url = pc_ctl.open_url(target)
            return "Открываю сайт: %s." % url
        if atype == "open_settings":
            key = target if target in pc_ctl.SETTINGS_PAGES else self._settings_topic(target)
            title = pc_ctl.open_settings(key)
            return "Открываю параметры: %s." % title
        if atype == "press_key":
            name = pc_ctl.key_combo(target)
            return "Нажимаю клавиши: %s." % name
        if atype == "type_text":
            ok = pc_ctl._paste_text(target)
            return ("Напечатала: «%s»." % target) if ok else "Не получилось напечатать текст: буфер обмена недоступен."
        if atype == "wait":
            try:
                sec = float(str(target).replace(",", "."))
            except ValueError:
                sec = 0.0
            sec = max(0.0, min(15.0, sec))
            time.sleep(sec)
            return "Подождала %s с." % (int(sec) if sec == int(sec) else sec)
        if atype == "say":
            return target or "Готово."
        return "Неизвестное действие: %s." % atype

    def _repeat_command(self, tn):
        """«повтори», «скажи ещё раз» — повторить последний ответ."""
        if re.fullmatch(r"(?:повтори|повторить|повтори пожалуйста|скажи еще раз|скажи еще раз пожалуйста|еще раз|повтори еще раз)", tn):
            if self._last_reply:
                return {"reply": self._last_reply, "actions": [], "ignored": False}
            return {"reply": "Мне пока нечего повторять.", "actions": [], "ignored": False}
        return None

    def _dispatch(self, text):
        tn = self._norm_pc_text(text)
        if self.voice_picking():
            vc = self._voice_command(tn)
            if vc is not None:
                return vc
        greet = self.parse_greeting(text)
        if greet:
            known = self.switch_person(greet)
            if known:
                return {"reply": "Здравствуйте, %s! Рада вас слышать." % known, "actions": [], "ignored": False}
            return {
                "reply": "Здравствуйте! Я не знаю имени %s. Давайте познакомимся — нажмите «Знакомство с Евой» в панели." % greet,
                "actions": [], "ignored": False,
            }
        rep = self._repeat_command(tn)
        if rep is not None:
            return rep
        if re.fullmatch(r"(?:забудь|очисти|сбрось|сотри)\s+(?:контекст|историю|память диалога|разговор|диалог)", tn):
            self.llm.clear_history()
            return {"reply": "Хорошо, забыла контекст разговора.", "actions": [], "ignored": False}
        ca = self.find_command_action(tn)
        if ca is not None:
            return ca
        pp = self._people_command(tn)
        if pp is not None:
            return pp
        vc = self._voice_command(tn)
        if vc is not None:
            return vc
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
        tn = self._norm_pc_text(text)
        if re.fullmatch(r"(?:запиши|запомни|сохрани|зарегистрируй)\s+(?:мой|мою)?\s*(?:голос|голосок)(?:\s+пожалуйста)?", tn):
            return {"reply": self.enroll_voice_start(), "actions": [], "ignored": False}
        de = self._delete_unknown_by_number(tn)
        if de is not None:
            return {"reply": de, "actions": [], "ignored": False}
        auc = self._answer_urls_command(tn)
        if auc is not None:
            return auc
        pol = self.politeness_text_reply(text)
        if pol:
            return {"reply": pol, "actions": [], "ignored": False}
        res = self.commands.handle(text)
        if res is not None:
            reply, actions = res
            return {"reply": reply, "actions": actions, "ignored": False}
        pc = self._pc_command(text)
        if pc is not None:
            return pc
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
            return {"reply": self.see(text), "actions": [], "ignored": False, "vision": True}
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
        au = self.answer_from_urls(text)
        if au is not None:
            return au
        with self._lock:
            reply = self.llm.chat(text)
        return {"reply": reply, "actions": [], "ignored": False, "llm": True}

    UI_SECTIONS = (
        ("режимы", "p-modes", "", "Режимы"),
        ("режим", "p-modes", "", "Режимы"),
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
        ("непонятные вопросы и команды", "p-unknown", "", "Непонятные вопросы и команды"),
        ("непонятные вопросы", "p-unknown", "", "Непонятные вопросы и команды"),
        ("непонятные", "p-unknown", "", "Непонятные вопросы и команды"),
        ("действия по команде", "p-unknown", "", "Действия по команде"),
        ("умные розетки", "p-plugs", "", "Умные розетки"),
        ("розетки", "p-plugs", "", "Умные розетки"),
        ("проверка текстом", "p-text", "", "Проверка текстом"),
        ("url для ответов", "p-urls", "", "URL для ответов"),
        ("урл для ответов", "p-urls", "", "URL для ответов"),
        ("ю ар эл для ответов", "p-urls", "", "URL для ответов"),
        ("адреса для ответов", "p-urls", "", "URL для ответов"),
        ("сайты для ответов", "p-urls", "", "URL для ответов"),
        ("сайт для ответов", "p-urls", "", "URL для ответов"),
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
        ("показать кнопки активного окна", "ca-buttons", "Показать кнопки активного окна"),
        ("кнопки активного окна", "ca-buttons", "Показать кнопки активного окна"),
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
        ("добавить розетку", "p-add", "Добавить розетку"),
        ("найти розетку", "plug-find", "Найти розетку"),
        ("спросить", "send", "Спросить"),
        ("сохранить", "qa-save", "Сохранить"),
        ("новая запись", "qa-reset", "Новая запись"),
        ("применить словарь", "qa-apply", "Применить"),
        ("сохранить url для ответов", "urls-save", "Сохранить"),
        ("сохранить адреса для ответов", "urls-save", "Сохранить"),
        ("проверить адреса для ответов", "urls-check", "Проверить адреса"),
        ("проверить url для ответов", "urls-check", "Проверить адреса"),
        ("проверить адреса", "urls-check", "Проверить адреса"),
        ("очистить адреса для ответов", "urls-clear", "Очистить"),
        ("очистить url для ответов", "urls-clear", "Очистить"),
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
        if re.search(r"\s+в\s+(?:окне|окошке|программе)\s+", t):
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
        try:
            shown = self.images.prepare_jpeg(jpeg, 360)
        except Exception:
            shown = jpeg
        self.set_image(jpeg=shown, title="Снимок камеры", query=text or "")
        with self._lock:
            return self.llm.look(text, jpeg)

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

    @staticmethod
    def _url_from_spoken(raw):
        """Превращает произнесённый адрес в строку URL: «пример точка ру слэш faq» → «пример.ру/faq»."""
        s = (raw or "").strip().lower().replace("ё", "е").replace("пожалуйста", " ")
        s = re.sub(r"(https?)\s+(?:двоеточие|:)\s*(?:слэш|слеш|/)\s*(?:слэш|слеш|/)", r"\1://", s)
        s = re.sub(r"\bточка\b", ".", s)
        s = re.sub(r"\bдвоеточие\b", ":", s)
        s = re.sub(r"\b(?:слэш|слеш)\b", "/", s)
        s = re.sub(r"\bдефис\b", "-", s)
        return re.sub(r"\s+", "", s)

    def _answer_urls_command(self, tn):
        """Голосовые команды «URL для ответов»: список, добавление, удаление, очистка."""
        t = (tn or "").strip()
        if not t:
            return None
        if not re.search(r"для\s+ответ(?:ов|а)\b", t):
            return None
        au = getattr(self, "answer_urls", None)
        if au is None:
            return None
        urls = au.list()
        if re.fullmatch(
            r"(?:какие|какой|покажи|назови|перечисли|дай|выведи|список|какие\s+есть)\s+"
            r"(?:у\s+тебя\s+|сейчас\s+)?"
            r"(?:сайты|сайтов|сайт|адреса|адресов|адрес|url|урл|ссылки|ссылок|список)"
            r"(?:\s+для\s+ответов)?(?:\s+есть)?",
            t,
        ) and re.search(r"для\s+ответ(?:ов|а)", t):
            if not urls:
                return {"reply": "Список URL для ответов пуст — добавьте адреса в разделе «URL для ответов».", "actions": [], "ignored": False}
            return {"reply": "Для ответов указано сайтов: %d — %s." % (len(urls), "; ".join(urls[:8]) + (" …" if len(urls) > 8 else "")),
                    "actions": [], "ignored": False}
        if re.fullmatch(r"(?:очисти|очистить|удали|удалить|убери|убрать|сотри|стереть)\s+(?:все\s+)?(?:сайты|адреса|url|урл|ссылки)\s+для\s+ответ(?:ов|а)", t):
            au.clear()
            return {"reply": "Очистила список URL для ответов.", "actions": [], "ignored": False}
        m = re.match(r"(?:удали|удалить|убери|убрать|сотри|стереть)\s+(?:сайт|адрес|url|урл|ссылку)\s+для\s+ответ(?:ов|а)\s+(.+)$", t)
        if m:
            frag = self._url_from_spoken(m.group(1))
            removed = au.remove_url(frag)
            if removed:
                return {"reply": "Удалила из URL для ответов: %s." % "; ".join(removed), "actions": [], "ignored": False}
            return {"reply": "Такого адреса в списке URL для ответов нет.", "actions": [], "ignored": False}
        m = re.match(r"(?:добавь|добавить|запомни|запиши|внеси)\s+(?:сайт|адрес|url|урл|ссылку)\s+для\s+ответ(?:ов|а)\s+(.+)$", t)
        if m:
            raw = self._url_from_spoken(m.group(1))
            parsed, errs = parse_urls(raw)
            if not parsed:
                return {"reply": "Не разобрала адрес. Скажите, например: «добавь сайт для ответов example.ru/faq», или впишите адреса в разделе «URL для ответов».",
                        "actions": [], "ignored": False}
            all_urls, errs = au.add_urls(parsed[0])
            return {"reply": "Добавила сайт для ответов: %s. Всего адресов: %d." % (parsed[0], len(all_urls)),
                    "actions": [], "ignored": False}
        return None

    def answer_from_urls(self, text):
        """«URL для ответов»: ищет ответ на вопрос на сохранённых сайтах (перед нейросетью)."""
        au = getattr(self, "answer_urls", None)
        if au is None or not au.list():
            return None
        try:
            res = au.answer(text)
        except Exception:
            log.exception("Ошибка поиска по URL для ответов")
            return None
        if not res or not res.get("ok"):
            if res and res.get("error") == "страницы недоступны":
                log.info("URL для ответов: %s", res.get("reply"))
            return None
        url = res.get("url") or ""
        host = urllib.parse.urlparse(url).netloc or url
        title = (res.get("title") or "").strip()
        snippet = (res.get("snippet") or "").strip()
        reply = "Нашла на сайте %s: %s" % (host, snippet)
        links = [{"title": title or host, "url": url, "page": "", "snippet": snippet[:200]}]
        for p in (res.get("pages") or []):
            if p.get("url") and p["url"] != url and p.get("ok"):
                links.append({"title": p.get("title") or p["url"], "url": p["url"], "page": "", "snippet": ""})
        with self._lock:
            self._links_seq += 1
            self._links = {"seq": self._links_seq, "topic": (text or "")[:120], "links": links, "time": time.strftime("%H:%M:%S")}
        log.info("Ответ с сайта %s на вопрос %r: %s", host, (text or "")[:80], snippet[:120])
        return {"reply": reply, "actions": [], "ignored": False, "links": links, "topic": (text or "")[:120], "answer_url": url}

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
