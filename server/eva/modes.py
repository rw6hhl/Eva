"""Режимы «Евы»: фразы вежливости, напоминания, потоковый детектор кашля/чихания и обучение кашля."""

import json
import logging
import math
import os
import random
import re
import threading
import time
from collections import deque

import numpy as np

log = logging.getLogger("eva.modes")

SAMPLE_RATE = 16000
FRAME = 320
FFT_SIZE = 1024


def normalize_phrase(text):
    """Приводит фразу к виду для сравнения: нижний регистр, без ё, знаков и лишних пробелов."""
    t = (text or "").strip().lower().replace("ё", "е")
    t = re.sub(r"[«»\"'`„“”()]", " ", t)
    t = re.sub(r"[.,!?;:—–\-…]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


POLITE_RULES = (
    ("hello", re.compile(r"^(?:здравствуйте|здравствуй|привет|приветствую|доброго времени суток|доброго здоровья)$")),
    ("thanks", re.compile(
        r"^(?:спасибо|спасибочки|благодарю|спасибо большое|большое спасибо|спасибо тебе|"
        r"спасибо тебе большое|благодарю тебя|спасибо огромное|огромное спасибо|"
        r"спасибо вам|спасибо вам большое|благодарю вас|спасибо за помощь|благодарю за помощь|"
        r"спасибо за работу)$")),
    ("nothanks", re.compile(r"^(?:не за что|незачто)$")),
    ("sorry", re.compile(r"^(?:извини|извините|прости|простите|извиняюсь)$")),
    ("appetit", re.compile(r"^приятного аппетита$")),
    ("health", re.compile(r"^(?:будь здорова|будьте здоровы)$")),
    ("nazdorovye", re.compile(r"^на здоровье$")),
    ("par", re.compile(r"^с легким паром$")),
    ("morning", re.compile(r"^(?:доброе утро|с добрым утром)$")),
    ("day", re.compile(r"^добрый день$")),
    ("evening", re.compile(r"^добрый вечер$")),
    ("evening_wish", re.compile(r"^(?:приятного вечера|хорошего вечера)$")),
    ("night", re.compile(r"^(?:спокойной ночи|доброй ночи)$")),
    ("farewell", re.compile(
        r"^(?:до свидания|до встречи|всего доброго|всего хорошего|прощай|прощайте|пока|счастливо)$")),
    ("howru", re.compile(
        r"^(?:как дела|как у тебя дела|как ты|как твои дела|как настроение|как твое настроение)$")),
    ("praise", re.compile(r"^(?:молодец|умница|ты молодец|ты умница)$")),
    ("luck", re.compile(r"^(?:удачи|удачи тебе|хорошего дня|удачного дня)$")),
)

POLITE_PHRASES = {
    "hello": ["Здравствуйте! Рада вас слышать.", "Здравствуйте! Чем могу помочь?", "Доброго времени суток!"],
    "thanks": ["Пожалуйста!", "Не за что!", "Всегда пожалуйста!", "На здоровье!", "Всегда рада помочь!"],
    "nothanks": ["Пожалуйста!", "Обращайтесь!", "Рада была помочь!"],
    "sorry": ["Ничего страшного!", "Всё в порядке!", "Не переживайте!"],
    "appetit": ["Спасибо! И вам приятного аппетита!", "Спасибо! Приятного аппетита!"],
    "health": ["Спасибо!", "Спасибо большое!"],
    "nazdorovye": ["Спасибо!", "Кушайте на здоровье!"],
    "par": ["Спасибо! С лёгким паром!", "С лёгким паром!"],
    "morning": ["Доброе утро! Хорошего дня!", "Доброе утро!", "С добрым утром!"],
    "day": ["Добрый день! Хорошего настроения!", "Добрый день!"],
    "evening": ["Добрый вечер! Приятного вечера!", "Добрый вечер!"],
    "evening_wish": ["Спасибо! И вам приятного вечера!", "Приятного вечера!"],
    "night": ["Спокойной ночи! Сладких снов!", "Спокойной ночи!"],
    "farewell": ["До встречи!", "Всего доброго! До встречи!", "До свидания!"],
    "howru": ["Всё хорошо, спасибо! А у вас как дела?", "Всё замечательно, спасибо! А как ваши дела?"],
    "praise": ["Спасибо! Мне очень приятно!", "Спасибо, стараюсь!"],
    "luck": ["Спасибо! И вам удачи!", "Спасибо! Хорошего дня!"],
}

EVENT_PHRASES = {
    "cough": [
        "Не болейте, пожалуйста!",
        "Не болейте, пожалуйста! Выпейте тёплого чаю.",
        "Ох, вы кашляете. Не болейте, пожалуйста!",
        "Не болейте, пожалуйста! Берегите себя.",
    ],
    "sneeze": [
        "Будьте здоровы!",
        "Будьте здоровы! Берегите себя.",
        "Апчхи! Будьте здоровы!",
        "Будьте здоровы! Только не простудитесь.",
    ],
    "laugh": [
        "Рада, что вам весело!",
        "Улыбаюсь вместе с вами!",
        "Хорошее настроение — это здорово!",
    ],
    "hmm": [
        "Вы что-то задумались?",
        "Я слушаю.",
        "О чём думаете?",
    ],
    "yawn": [
        "Вы, кажется, устали. Отдохните немного.",
        "Скучно вам? Я могу рассказать что-нибудь интересное.",
    ],
    "whistle": [
        "Как красиво!",
        "Ух ты, свистите!",
    ],
}

PHRASE_GROUPS = (
    ("hello", "Вежливость: приветствие"),
    ("thanks", "Вежливость: «спасибо»"),
    ("nothanks", "Вежливость: «не за что»"),
    ("sorry", "Вежливость: «извините»"),
    ("appetit", "Вежливость: «приятного аппетита»"),
    ("health", "Вежливость: «будьте здоровы»"),
    ("nazdorovye", "Вежливость: «на здоровье»"),
    ("par", "Вежливость: «с лёгким паром»"),
    ("morning", "Вежливость: утро"),
    ("day", "Вежливость: день"),
    ("evening", "Вежливость: вечер"),
    ("evening_wish", "Вежливость: «приятного вечера»"),
    ("night", "Вежливость: «спокойной ночи»"),
    ("farewell", "Вежливость: прощание"),
    ("howru", "Вежливость: «как дела»"),
    ("praise", "Вежливость: похвала"),
    ("luck", "Вежливость: «удачи»"),
    ("cough", "Звуки: кашель"),
    ("sneeze", "Звуки: чихание"),
    ("laugh", "Звуки: смех"),
    ("hmm", "Звуки: «хм»"),
    ("yawn", "Звуки: зевота"),
    ("whistle", "Звуки: свист"),
    ("reminder", "Режим напоминания"),
)

REMINDER_PHRASES = [
    "Ева на связи.",
    "Ох-ох-ох, вы опять про меня забыли.",
    "Ева на связи. Если что — просто позовите меня.",
    "Ох-ох-ох, вы опять про меня забыли. Я здесь, если понадоблюсь.",
    "Ева на связи. Скучно без ваших вопросов.",
    "Ох-ох-ох, вы опять про меня забыли. Скажите «Ева», если нужно что-то сделать.",
    "Я на связи и готова помочь.",
]

SNEEZE_TEXT_RE = re.compile(r"^(?:апчхи+|апчи+|ачхи+|пчхи+|чих|чихаю|чихание|чихнул|чихнула|чихать|чихну)$")
COUGH_TEXT_RE = re.compile(r"^(?:кх+|кхм+|кхе+|кха+|кашель|кашляю|кашлянул|кашлянула|кашлять|кашляну)$")
LAUGH_TEXT_RE = re.compile(r"^(?:а?х[аеи]\s?){2,}$|^(?:смех|смешно|смеюсь|смеется|смеются|хихикаю|хохочу|ахаха|ахахаха|хаха|хахаха)$")
YAWN_TEXT_RE = re.compile(r"^(?:зевок|зеваю|зевнул|зевнула|зевнуть|зевота|зевая)$")
WHISTLE_TEXT_RE = re.compile(r"^(?:свист|свистит|свистнул|свистнула|свистеть|свищу)$")
HMM_TEXT_RE = re.compile(r"^(?:хм+|задумался|задумалась)$")

NOISE_FLAT = 0.09
NOISE_CEN = 1000.0
NOISE_ZCR = 0.15


def match_polite_text(text):
    """Возвращает ключ вежливой фразы («thanks», «sorry», ...) или None."""
    t = normalize_phrase(text)
    if not t:
        return None
    for key, rx in POLITE_RULES:
        if rx.match(t):
            return key
    return None


def detect_sound_text(text):
    """Кашель/чихание, распознанные ASR как «апчхи», «кх» и т.п. → 'sneeze'|'cough'|None."""
    t = normalize_phrase(text)
    if not t:
        return None
    if SNEEZE_TEXT_RE.match(t):
        return "sneeze"
    if COUGH_TEXT_RE.match(t):
        return "cough"
    if LAUGH_TEXT_RE.match(t):
        return "laugh"
    if YAWN_TEXT_RE.match(t):
        return "yawn"
    if WHISTLE_TEXT_RE.match(t):
        return "whistle"
    if HMM_TEXT_RE.match(t):
        return "hmm"
    return None


def _make_spectral_kit():
    win = np.hanning(FRAME).astype(np.float32)
    freqs = np.fft.rfftfreq(FFT_SIZE, 1.0 / SAMPLE_RATE)[1:]
    return win, freqs.astype(np.float32), (freqs >= 3000.0)


_WIN, _FREQS, _HF_MASK = _make_spectral_kit()


def frame_features(frame):
    """Признаки одного кадра 20 мс: громкость, спектральный центроид, плоскостность, доля ВЧ, ZCR."""
    rms = float(np.sqrt(np.mean(frame * frame)))
    feats = {"rms": rms, "cen": 0.0, "flat": 0.0, "hf": 0.0, "zcr": 0.0}
    if rms > 0.005:
        sp = np.abs(np.fft.rfft(frame * _WIN, FFT_SIZE)) ** 2
        sp = sp[1:]
        tot = float(sp.sum()) + 1e-12
        feats["cen"] = float((_FREQS * sp).sum() / tot)
        feats["flat"] = float(np.exp(np.mean(np.log(sp + 1e-12))) / (np.mean(sp) + 1e-12))
        feats["hf"] = float(sp[_HF_MASK].sum() / tot)
        feats["zcr"] = float(np.mean(np.abs(np.diff(np.sign(frame))) > 0))
    return feats


def is_noise_frame(x):
    return x["flat"] >= NOISE_FLAT and x["cen"] >= NOISE_CEN and x["zcr"] >= NOISE_ZCR


def _aggregate_strong(strong):
    w = sum(x["rms"] ** 2 for x in strong) + 1e-12
    return {
        "cen": float(sum(x["cen"] * x["rms"] ** 2 for x in strong) / w),
        "hf": float(sum(x["hf"] * x["rms"] ** 2 for x in strong) / w),
        "flat": float(sum(x["flat"] * x["rms"] ** 2 for x in strong) / w),
        "zcr": float(sum(x["zcr"] * x["rms"] ** 2 for x in strong) / w),
    }


def extract_sound_features(pcm):
    """Ищет в записи самую громкую звуковую вспышку и считает её признаки для обучения.

    Возвращает (dict, None) или (None, текст ошибки).
    """
    data = np.asarray(pcm, dtype=np.float32).reshape(-1)
    n = len(data) // FRAME
    if n < 4:
        return None, "запись слишком короткая"
    feats = [frame_features(data[i * FRAME:(i + 1) * FRAME]) for i in range(n)]
    rms_arr = np.array([f["rms"] for f in feats], dtype=np.float32)
    floor = float(np.percentile(rms_arr, 20))
    peak = float(rms_arr.max())
    if peak < max(0.02, floor * 3.0):
        return None, "звук слишком тихий — подойдите ближе к микрофону и повторите"
    strong_th = max(0.02, floor * 2.5, peak * 0.30)
    strong_idx = [i for i, f in enumerate(feats) if f["rms"] >= strong_th]
    if len(strong_idx) < 3:
        return None, "звук не распознан — попробуйте ещё раз"
    clusters = []
    cur = [strong_idx[0]]
    for i in strong_idx[1:]:
        if i - cur[-1] > 8:
            clusters.append(cur)
            cur = [i]
        else:
            cur.append(i)
    clusters.append(cur)
    best = max(clusters, key=lambda c: sum(feats[i]["rms"] ** 2 for i in c))
    span = (best[-1] - best[0] + 1) * FRAME / SAMPLE_RATE
    if span < 0.06:
        return None, "слишком короткий звук — нужен один кашель"
    if span > 2.4:
        return None, "слишком длинный звук — покашляйте один раз"
    strong = [feats[i] for i in best]
    agg = _aggregate_strong(strong)
    vec = {
        "dur": round(float(span), 3),
        "cen": round(agg["cen"], 1),
        "hf": round(agg["hf"], 3),
        "flat": round(agg["flat"], 3),
        "zcr": round(agg["zcr"], 3),
        "peak": round(peak, 4),
    }
    return vec, None


class PhraseBook:
    """Фразы режимов: выбор без повтора одной и той же фразы два раза подряд, свои фразы из настроек."""

    def __init__(self):
        self._lock = threading.Lock()
        self._last = {}
        self._custom = {}

    def set_custom(self, data):
        out = {}
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, str):
                    items = [x.strip() for x in re.split(r"[\r\n;]+", v) if x.strip()]
                elif isinstance(v, list):
                    items = [str(x).strip() for x in v if str(x).strip()]
                else:
                    continue
                items = items[:30]
                if items:
                    out[str(k)] = items
        with self._lock:
            self._custom = out

    def custom_snapshot(self):
        with self._lock:
            return dict(self._custom)

    @staticmethod
    def _defaults(key):
        if key in POLITE_PHRASES:
            return list(POLITE_PHRASES[key])
        if key in EVENT_PHRASES:
            return list(EVENT_PHRASES[key])
        if key == "reminder":
            return list(REMINDER_PHRASES)
        return []

    def _pick(self, key, phrases):
        with self._lock:
            custom = self._custom.get(str(key))
            if custom:
                phrases = custom
            else:
                phrases = list(phrases or [])
            if not phrases:
                return ""
            if len(phrases) == 1:
                return phrases[0]
            last = self._last.get(key)
            cand = [p for p in phrases if p != last] or phrases
            choice = random.choice(cand)
            self._last[key] = choice
            return choice

    def polite(self, kind):
        return self._pick(kind, self._defaults(kind) if kind in POLITE_PHRASES else [])

    def event(self, kind):
        return self._pick(kind, self._defaults(kind) if kind in EVENT_PHRASES else [])

    def reminder(self):
        return self._pick("reminder", REMINDER_PHRASES)

    def phrase_snapshot(self):
        """Список категорий фраз для редактора в панели: ключ, название, действующие фразы."""
        with self._lock:
            custom = dict(self._custom)
        out = []
        for key, label in PHRASE_GROUPS:
            phrases = custom.get(key) or self._defaults(key)
            out.append({"key": key, "label": label, "phrases": list(phrases or []), "custom": bool(custom.get(key))})
        return out


class CoughTrainer:
    """Обучение кашля/чиханию: хранит образцы пользователя (cough_train.json) и сравнивает с ними звук."""

    MAX_SAMPLES = 12
    MATCH_DIST = 0.9

    def __init__(self, path=None):
        self.path = path
        self._lock = threading.Lock()
        self._items = []
        if path and os.path.exists(path):
            self.load()

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("items") if isinstance(data, dict) else None
            if isinstance(items, list):
                self._items = [
                    it for it in items
                    if isinstance(it, dict) and it.get("kind") in ("cough", "sneeze") and "cen" in it
                ]
            log.info("Обучение кашля: загружено образцов — %d", len(self._items))
        except Exception:
            log.exception("Не удалось загрузить образцы обучения кашля")

    def save(self):
        if not self.path:
            return
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"items": self._items, "updated": time.strftime("%Y-%m-%d %H:%M:%S")},
                          f, ensure_ascii=False, indent=2)
        except Exception:
            log.exception("Не удалось сохранить образцы обучения кашля")

    def has_items(self):
        with self._lock:
            return len(self._items) > 0

    def snapshot(self):
        with self._lock:
            items = list(self._items)
        return {
            "count": len(items),
            "cough": len([it for it in items if it.get("kind") == "cough"]),
            "sneeze": len([it for it in items if it.get("kind") == "sneeze"]),
            "items": [{
                "kind": it.get("kind", ""),
                "time": it.get("time", ""),
                "dur": it.get("dur", 0),
                "cen": it.get("cen", 0),
                "peak": it.get("peak", 0),
            } for it in items[-12:]],
        }

    def add_item(self, kind, vec):
        if kind not in ("cough", "sneeze") or not isinstance(vec, dict):
            return None
        item = dict(vec)
        item["kind"] = kind
        item["time"] = time.strftime("%H:%M:%S")
        with self._lock:
            self._items.append(item)
            if len(self._items) > self.MAX_SAMPLES:
                self._items = self._items[-self.MAX_SAMPLES:]
            self.save()
        return item

    def clear(self):
        with self._lock:
            self._items = []
            self.save()
        log.info("Обучение кашля: образцы очищены")

    def train_from_mic(self, kind, seconds=4.0):
        """Записывает звук с микрофона компьютера и сохраняет образец кашля/чихания."""
        if kind not in ("cough", "sneeze"):
            return False, "неизвестный тип образца"
        try:
            seconds = max(1.5, min(8.0, float(seconds or 4.0)))
        except (TypeError, ValueError):
            seconds = 4.0
        try:
            import sounddevice as sd
        except Exception as exc:
            return False, "модуль sounddevice недоступен: %s" % exc
        try:
            rec = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1,
                         dtype="float32", blocking=True)
            pcm = np.asarray(rec, dtype=np.float32).reshape(-1)
        except Exception as exc:
            return False, "не удалось записать с микрофона: %s" % exc
        vec, err = extract_sound_features(pcm)
        if vec is None:
            return False, err or "звук не распознан"
        self.add_item(kind, vec)
        label = "кашель" if kind == "cough" else "чихание"
        log.info("Обучение: образец (%s): dur=%.2f cen=%.0f hf=%.2f flat=%.2f zcr=%.2f",
                 label, vec["dur"], vec["cen"], vec["hf"], vec["flat"], vec["zcr"])
        return True, "Образец сохранён (%s): длительность %.2f с, центр. частота %.0f Гц." % (
            label, vec["dur"], vec["cen"])

    @staticmethod
    def _distance(a, b):
        dc = abs(math.log2((float(a.get("cen", 0)) + 100.0) / (float(b.get("cen", 0)) + 100.0)))
        ddur = abs(math.log((float(a.get("dur", 0.2)) + 0.05) / (float(b.get("dur", 0.2)) + 0.05)))
        dflat = abs(float(a.get("flat", 0.0)) - float(b.get("flat", 0.0)))
        dhf = abs(float(a.get("hf", 0.0)) - float(b.get("hf", 0.0)))
        dzcr = abs(float(a.get("zcr", 0.0)) - float(b.get("zcr", 0.0)))
        return 0.8 * dc + 0.7 * ddur + 1.5 * dflat + 1.2 * dhf + 1.5 * dzcr

    def classify(self, vec):
        """Возвращает 'cough'|'sneeze' по ближайшему обученному образцу или None."""
        if not isinstance(vec, dict):
            return None
        with self._lock:
            items = list(self._items)
        if not items:
            return None
        best = None
        for it in items:
            d = self._distance(vec, it)
            if best is None or d < best[0]:
                best = (d, it.get("kind"))
        if best is not None and best[0] <= self.MATCH_DIST:
            return best[1]
        return None


class SoundEventDetector:
    """Потоковый детектор коротких неречевых звуков (кашель, чихание) по кадрам 20 мс.

    Ищем короткую громкую шумовую вспышку: у шума высокая спектральная плоскостность,
    высокий спектральный центроид и высокая доля переходов через ноль, тогда как у речи
    (гласные) плоскостность низкая. Чихание — шумовая вспышка с высоким центроидом или
    большой долей высоких частот; кашель — более низкочастотная короткая вспышка.
    Если передан CoughTrainer с образцами, сначала сравниваем вспышку с обученными
    образцами пользователя (и порог громкости чуть ниже).
    """

    LOUD_MIN = 0.04
    FRAME_S = FRAME / SAMPLE_RATE
    COOLDOWN_S = 4.0

    def __init__(self, trainer=None):
        self.trainer = trainer
        self._last_event = {}
        self._floor = 0.01
        self._rest = np.zeros(0, dtype=np.float32)
        self._pre = deque(maxlen=8)
        self._buf = []
        self._active = False
        self._quiet = 0
        self._loud_th = self.LOUD_MIN
        self._last_feed = 0.0

    def reset(self):
        """Сбрасывает незавершённую вспышку (например, когда Ева замолчала/перестала слушать)."""
        self._rest = np.zeros(0, dtype=np.float32)
        self._pre.clear()
        self._buf = []
        self._active = False
        self._quiet = 0
        self._last_feed = 0.0

    def feed(self, pcm):
        """pcm: float32 mono 16000 Гц. Возвращает список событий: 'cough' и/или 'sneeze'."""
        events = []
        data = np.asarray(pcm, dtype=np.float32)
        if data.size == 0:
            return events
        now = time.monotonic()
        if self._last_feed and (now - self._last_feed) > 0.6:
            self.reset()
        self._last_feed = now
        data = np.concatenate([self._rest, data])
        n = len(data) // FRAME
        self._rest = data[n * FRAME:]
        for i in range(n):
            feats = frame_features(data[i * FRAME:(i + 1) * FRAME])
            events.extend(self._on_frame(feats))
        return events

    def _trained(self):
        tr = getattr(self, "trainer", None)
        return bool(tr is not None and tr.has_items())

    def _on_frame(self, f):
        rms = f["rms"]
        if not self._active:
            if self._trained():
                loud_th = max(0.02, self._floor * 3.0)
            else:
                loud_th = max(self.LOUD_MIN, self._floor * 5.0)
            if rms >= loud_th:
                self._active = True
                self._loud_th = loud_th
                self._buf = list(self._pre) + [f]
                self._quiet = 0
            else:
                if rms < 0.03:
                    self._floor = 0.995 * self._floor + 0.005 * max(rms, 0.001)
                    self._floor = max(0.002, min(0.05, self._floor))
                self._pre.append(f)
            return []
        self._buf.append(f)
        if rms >= self._loud_th * 0.75:
            self._quiet = 0
        else:
            self._quiet += 1
        done = self._quiet * self.FRAME_S >= 0.16
        if not done and len(self._buf) * self.FRAME_S > 3.0:
            done = True
        if not done:
            return []
        kind = self._classify(self._buf)
        self._active = False
        self._buf = []
        self._pre.clear()
        if kind:
            now = time.monotonic()
            if now - self._last_event.get(kind, 0.0) >= self.COOLDOWN_S:
                self._last_event[kind] = now
                return [kind]
        return []

    def _burst_vector(self, buf):
        peak = max(x["rms"] for x in buf)
        strong_th = max(0.02, peak * 0.30)
        idx = [i for i, x in enumerate(buf) if x["rms"] >= strong_th]
        if len(idx) < 3:
            return None
        span = (idx[-1] - idx[0] + 1) * self.FRAME_S
        if span < 0.06 or span > 2.4:
            return None
        vec = _aggregate_strong([buf[i] for i in idx])
        vec["dur"] = float(span)
        vec["peak"] = float(peak)
        return vec

    def _classify(self, buf):
        if len(buf) < 4:
            return None
        peak = max(x["rms"] for x in buf)
        trained = self._trained()
        min_peak = max(0.02, self._floor * 2.0) if trained else max(0.05, self._floor * 3.0)
        if peak < min_peak:
            return None
        if trained:
            vec = self._burst_vector(buf)
            if vec is not None:
                kind = self.trainer.classify(vec)
                if kind:
                    return kind
        strong_th = max(0.035, peak * 0.30)
        strong_idx = [i for i, x in enumerate(buf) if x["rms"] >= strong_th]
        if not strong_idx:
            return None
        first, last = strong_idx[0], strong_idx[-1]
        span = (last - first + 1) * self.FRAME_S
        if span < 0.10 or span > 2.4:
            return None
        strong = [buf[i] for i in strong_idx]
        noise = [x for x in strong if is_noise_frame(x)]
        if len(noise) * self.FRAME_S < 0.12:
            return None
        e_all = sum(x["rms"] ** 2 for x in strong) + 1e-12
        e_noise = sum(x["rms"] ** 2 for x in noise)
        if e_noise / e_all < 0.12:
            return None
        w = e_noise + 1e-12
        cen = sum(x["cen"] * x["rms"] ** 2 for x in noise) / w
        hf = sum(x["hf"] * x["rms"] ** 2 for x in noise) / w
        if cen >= 2400.0 or hf >= 0.30:
            return "sneeze"
        return "cough"
