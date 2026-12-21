import logging
import re

import numpy as np
from piper_tts import PiperVoice
from piper_tts.config import SynthesisConfig

from .numerals import replace_dates, replace_numbers, replace_ordinal_digits
from .speech_rules import apply_speech_rules

log = logging.getLogger("eva.tts")

EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]+")

_TRANSLIT = {
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х",
    "i": "и", "j": "дж", "k": "к", "l": "л", "m": "м", "n": "н", "o": "о", "p": "п",
    "q": "к", "r": "р", "s": "с", "t": "т", "u": "у", "v": "в", "w": "в", "x": "кс",
    "y": "и", "z": "з",
}
_TRANSLIT_DIGRAPHS = [
    ("sh", "ш"), ("ch", "ч"), ("th", "с"), ("ph", "ф"), ("ck", "к"), ("oo", "у"),
    ("ee", "и"), ("wh", "в"), ("qu", "кв"), ("tion", "шн"), ("ing", "ин"),
]


def clean_for_speech(text):
    """Общая чистка текста перед озвучкой (без языковой подготовки чисел)."""
    text = text.replace("**", "").replace("__", "").replace("`", "")
    text = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", text)
    text = re.sub(r"^\s*[-*\u2022]\s+", "", text, flags=re.M)
    text = re.sub(r"[#>*_~|]", " ", text)
    text = EMOJI_RE.sub("", text)
    text = text.replace("\u00ab", "").replace("\u00bb", "").replace('"', "")
    # математические знаки — словами (для русской модели иначе пропускаются/падает)
    text = re.sub(r"\s*=\s*", " равно ", text)
    text = re.sub(r"\s*\+\s*", " плюс ", text)
    text = re.sub(r"\s*[×]\s*", " умножить на ", text)
    # «-» как минус (перед числом или между числами: -5, 5-3, 5 - 3) читается «минус»;
    # тире (—, –, − и дефис с пробелами) — это пауза, «минус» не читается
    text = re.sub(r"(?<=\d)\s*-\s*(?=\d)", " минус ", text)
    text = re.sub(r"(?<!\w)-(?=\d)", " минус ", text)
    text = re.sub(r"\s*[–—−]\s*", ", ", text)
    text = re.sub(r"\s+-\s+", ", ", text)
    text = re.sub(r"\s*,\s*", ", ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def prepare_ru_text(text):
    """Подготовка русского куска: ESP32, орфоэпические нормы, даты, порядковые, числа словами (Silero не читает цифры)."""
    text = text.replace("ESP32", "эс-пэ тридцать два").replace("ESP-32", "эс-пэ тридцать два")
    text = apply_speech_rules(text)
    text = replace_dates(text)
    text = replace_ordinal_digits(text)
    text = replace_numbers(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def split_by_script(text):
    """Делит текст на куски по алфавиту: ('ru', ...) и ('en', ...). Нейтральные символы
    (пробелы, знаки, цифры) прилипают к соседнему куску."""
    parts = []
    cur = ""
    cur_lang = None
    for ch in text:
        low = ch.lower()
        if "а" <= low <= "я" or low == "ё":
            lang = "ru"
        elif "a" <= low <= "z":
            lang = "en"
        else:
            lang = None
        if lang is None:
            cur += ch
            continue
        if cur_lang is None:
            cur_lang = lang
            cur += ch
        elif lang == cur_lang:
            cur += ch
        else:
            parts.append((cur_lang, cur))
            cur = ch
            cur_lang = lang
    if cur:
        parts.append((cur_lang or "ru", cur))
    return [(lang, chunk) for lang, chunk in parts if chunk.strip()]


def translit_en(text):
    """Резерв: английский текст русскими буквами (если английская модель недоступна)."""
    s = text.lower()
    for a, b in _TRANSLIT_DIGRAPHS:
        s = s.replace(a, b)
    out = []
    for ch in s:
        out.append(_TRANSLIT.get(ch, ch))
    res = "".join(out)
    return re.sub(r"\s+", " ", res).strip()


def split_text(text, limit=220):
    parts = re.split(r"(?<=[.!?])\s+", text)
    chunks, current = [], ""
    for part in parts:
        if not part:
            continue
        if len(current) + len(part) + 1 <= limit:
            current = (current + " " + part).strip()
        else:
            if current:
                chunks.append(current)
            current = part
    if current:
        chunks.append(current)
    return chunks


class Tts:
    """Piper TTS (onnxruntime, без GPU). Возвращает PCM s16le mono."""

    def __init__(self, model_path, length_scale=1.0, noise_scale=0.667, noise_w_scale=0.8):
        self.model_path = str(model_path)
        self.voice = PiperVoice.load(self.model_path)
        self.sample_rate = int(self.voice.config.sample_rate)
        self.syn_config = SynthesisConfig(
            length_scale=float(length_scale),
            noise_scale=float(noise_scale),
            noise_w_scale=float(noise_w_scale),
            normalize_audio=True,
        )

    def synthesize(self, text):
        text = prepare_ru_text(clean_for_speech(text))
        if not text:
            return np.zeros(0, dtype=np.int16)
        pieces = []
        for chunk in self.voice.synthesize(text, syn_config=self.syn_config):
            data = chunk.audio_int16_bytes
            if data:
                pieces.append(np.frombuffer(data, dtype="<i2").astype(np.int16))
        if not pieces:
            return np.zeros(0, dtype=np.int16)
        return np.concatenate(pieces)


class TtsSilero:
    """Silero TTS (torch, CPU): русская модель v5_ru (голоса xenia, kseniya, baya, aidar, eugene)
    и английская en v3_en (ленивая загрузка при первом английском тексте). Возвращает PCM s16le mono."""

    EN_SPEAKER = "en_56"
    EN_SAMPLE_RATE = 48000

    def __init__(self, language="ru", speaker_model="v5_ru", voice="kseniya", sample_rate=48000):
        import torch
        self._torch = torch
        self.voice_name = voice
        self.model_path = "silero:%s:%s" % (speaker_model, voice)
        self.sample_rate = int(sample_rate)
        self.model, _ = torch.hub.load(
            "snakers4/silero-models",
            "silero_tts",
            language=language,
            speaker=speaker_model,
            trust_repo=True,
        )
        self.model_en = None
        self._en_tried = False

    def _ensure_en(self):
        if self._en_tried:
            return self.model_en
        self._en_tried = True
        try:
            model, _ = self._torch.hub.load(
                "snakers4/silero-models",
                "silero_tts",
                language="en",
                speaker="v3_en",
                trust_repo=True,
            )
            self.model_en = model
            log.info("Silero EN-модель загружена (голос %s)", self.EN_SPEAKER)
        except Exception as exc:
            log.warning("Английская модель Silero недоступна (%s) — прочитаю английский транслитерацией.", exc)
            self.model_en = None
        return self.model_en

    def _synth_ru_piece(self, text):
        pieces = []
        for chunk in split_text(text):
            audio = self.model.apply_tts(
                text=chunk,
                speaker=self.voice_name,
                sample_rate=self.sample_rate,
                put_accent=True,
                put_yo=True,
            )
            if not isinstance(audio, self._torch.Tensor):
                audio = self._torch.as_tensor(audio)
            pieces.append(audio.detach().cpu().numpy().astype(np.float32))
        return np.concatenate(pieces) if pieces else np.zeros(0, dtype=np.float32)

    def _synth_en_piece(self, text):
        model = self._ensure_en()
        if model is None:
            raise RuntimeError("EN model unavailable")
        sr = self.EN_SAMPLE_RATE
        pieces = []
        for chunk in split_text(text):
            audio = model.apply_tts(text=chunk, speaker=self.EN_SPEAKER, sample_rate=sr)
            if not isinstance(audio, self._torch.Tensor):
                audio = self._torch.as_tensor(audio)
            arr = audio.detach().cpu().numpy().astype(np.float32)
            # привести к частоте русской модели, если они отличаются
            if sr != self.sample_rate and arr.size:
                from scipy.signal import resample_poly
                arr = resample_poly(arr, self.sample_rate, sr).astype(np.float32)
            pieces.append(arr)
        return np.concatenate(pieces) if pieces else np.zeros(0, dtype=np.float32)

    def synthesize(self, text):
        text = clean_for_speech(text)
        if not text:
            return np.zeros(0, dtype=np.int16)
        pieces = []
        for lang, chunk in split_by_script(text):
            if lang == "en":
                try:
                    arr = self._synth_en_piece(chunk)
                    if arr.size:
                        pieces.append(arr)
                    continue
                except Exception as exc:
                    log.warning("Английский синтез не удался (%s) — читаю по-русски (транслит).", exc)
                    chunk = translit_en(chunk)
            ru = prepare_ru_text(chunk)
            if not ru:
                continue
            arr = self._synth_ru_piece(ru)
            if arr.size:
                pieces.append(arr)
        if not pieces:
            return np.zeros(0, dtype=np.int16)
        arr = np.concatenate(pieces) if len(pieces) > 1 else pieces[0]
        arr = np.clip(arr, -1.0, 1.0)
        return (arr * 32767.0).astype(np.int16)


def create_tts(cfg, root):
    t = cfg["tts"]
    engine = (t.get("engine") or "piper").strip().lower()
    if engine == "silero":
        return TtsSilero(
            language=t.get("language", "ru"),
            speaker_model=t.get("speaker_model", "v5_ru"),
            voice=t.get("voice", "kseniya"),
            sample_rate=int(t.get("sample_rate", 48000)),
        )
    model_path = t["model"]
    if not __import__("os").path.isabs(model_path):
        model_path = __import__("os").path.join(root, model_path)
    return Tts(
        model_path=model_path,
        length_scale=t.get("length_scale", 1.0),
        noise_scale=t.get("noise_scale", 0.667),
        noise_w_scale=t.get("noise_w_scale", 0.8),
    )
