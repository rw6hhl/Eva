import json
import logging
import os
import re
import threading
import time

import numpy as np
from scipy.signal import resample_poly

log = logging.getLogger("eva.people")

MAX_PEOPLE = 10
FP_RATE = 8000


def _norm(text):
    t = (text or "").lower().replace("ё", "е")
    t = re.sub(r"[^а-яa-z\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def voice_fingerprint(pcm, sample_rate=16000):
    """Компактный отпечаток голоса: 16 полос логарифмического спектра (300–3400 Гц), нормализованный.

    pcm — float32/float64 в диапазоне -1..1 или int16; возвращает список из 16 чисел или None.
    """
    if pcm is None:
        return None
    arr = np.asarray(pcm)
    if arr.dtype == np.int16:
        arr = arr.astype(np.float32) / 32768.0
    arr = arr.astype(np.float32).ravel()
    if sample_rate != FP_RATE and sample_rate > 0:
        arr = resample_poly(arr, FP_RATE, int(sample_rate)).astype(np.float32)
    if arr.size < FP_RATE // 4:
        return None
    arr = arr - float(arr.mean())
    peak = float(np.abs(arr).max())
    if peak < 1e-3:
        return None
    arr = arr / peak
    n_fft = 512
    hop = 256
    window = np.hanning(n_fft).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, 1.0 / FP_RATE)
    edges = np.geomspace(300.0, 3400.0, 17)
    bands = [(freqs >= edges[i]) & (freqs < edges[i + 1]) for i in range(16)]
    acc = np.zeros(16, dtype=np.float64)
    frames = 0
    for start in range(0, arr.size - n_fft + 1, hop):
        seg = arr[start:start + n_fft] * window
        if float(np.sqrt(np.mean(seg * seg))) < 0.02:
            continue
        spec = np.abs(np.fft.rfft(seg)) ** 2
        for i, mask in enumerate(bands):
            if mask.any():
                acc[i] += float(spec[mask].sum())
        frames += 1
    if frames < 3:
        return None
    acc = np.log1p(acc / frames)
    norm = float(np.linalg.norm(acc))
    if norm < 1e-9:
        return None
    return [round(float(x), 5) for x in (acc / norm)]


def fp_distance(a, b):
    if not a or not b or len(a) != len(b):
        return 9.9
    va = np.asarray(a, dtype=np.float64)
    vb = np.asarray(b, dtype=np.float64)
    na, nb = np.linalg.norm(va), np.linalg.norm(vb)
    if na < 1e-9 or nb < 1e-9:
        return 9.9
    return float(1.0 - float(np.dot(va, vb) / (na * nb)))


class People:
    """До 10 человек, разговаривающих с Евой: имя, голосовой отпечаток, обучение и переключение."""

    def __init__(self, path, threshold=None):
        self.path = path
        self._lock = threading.Lock()
        self.items = []
        self._load()
        self.threshold = float(threshold) if threshold is not None else self._auto_threshold()

    def _auto_threshold(self):
        fps = [p.get("fp") for p in self.items if p.get("fp")]
        if len(fps) < 2:
            return 0.02
        worst = 0.0
        for i in range(len(fps)):
            for j in range(i + 1, len(fps)):
                d = fp_distance(fps[i], fps[j])
                if d < 9:
                    worst = max(worst, d)
        return max(0.02, min(0.06, worst * 1.5 + 0.01))

    def _load(self):
        if not os.path.exists(self.path):
            self._save()
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("people") if isinstance(data, dict) else data
            self.items = [p for p in (items or []) if isinstance(p, dict)]
        except Exception as exc:
            log.warning("people.json повреждён (%s), начинаю с пустого списка", exc)
            self.items = []

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"people": self.items}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def list(self):
        with self._lock:
            out = []
            for p in self.items:
                q = dict(p)
                q["has_voice"] = bool(q.pop("fp", None))
                q["samples"] = len(p.get("fp_all") or [])
                q.pop("fp_all", None)
                out.append(q)
            return out

    def find(self, pid):
        for p in self.items:
            if p["id"] == pid:
                return p
        return None

    def find_by_name(self, name):
        n = _norm(name)
        if not n:
            return None
        for p in self.items:
            names = [p.get("name", "")] + list(p.get("aliases") or [])
            if any(_norm(x) == n for x in names):
                return p
        return None

    def add(self, name, aliases=None, fp=None):
        nm = re.sub(r"\s+", " ", (name or "").strip()).strip(" .,!?")
        if not nm or len(nm) > 30:
            return None, "имя пустое или длиннее 30 символов"
        if isinstance(aliases, str):
            aliases = [a.strip() for a in aliases.split(",") if a.strip()]
        with self._lock:
            if len(self.items) >= MAX_PEOPLE:
                return None, "достигнут предел: до %d человек" % MAX_PEOPLE
            if self.find_by_name(nm) is not None:
                return None, "человек с именем «%s» уже есть" % nm
            person = {
                "id": "p" + str(int(time.time() * 1000)),
                "name": nm,
                "aliases": list(aliases or []),
                "fp": fp,
                "fp_all": [fp] if fp else [],
                "created": time.time(),
            }
            self.items.append(person)
            self._save()
            self.threshold = self._auto_threshold()
        return person, None

    def update(self, pid, name=None, aliases=None):
        with self._lock:
            p = self.find(pid)
            if p is None:
                return None, "не найден"
            if name is not None:
                nm = re.sub(r"\s+", " ", name.strip()).strip(" .,!?")
                if not nm:
                    return None, "имя пустое"
                p["name"] = nm
            if aliases is not None:
                if isinstance(aliases, str):
                    aliases = [a.strip() for a in aliases.split(",") if a.strip()]
                p["aliases"] = list(aliases)
            self._save()
            return dict(p), None

    def remove(self, pid):
        with self._lock:
            before = len(self.items)
            self.items = [p for p in self.items if p["id"] != pid]
            self._save()
            self.threshold = self._auto_threshold()
            return len(self.items) < before

    def add_voice(self, pid, pcm, sample_rate=16000, max_samples=5):
        """Добавляет один образец голоса (до max_samples на человека, старые вытесняются)."""
        fp = voice_fingerprint(pcm, sample_rate)
        if fp is None:
            return False, "голос не распознан как речь (слишком коротко или тихо)"
        with self._lock:
            p = self.find(pid)
            if p is None:
                return False, "человек не найден"
            all_fp = list(p.get("fp_all") or [])
            if p.get("fp") and not all_fp:
                all_fp.append(p["fp"])
            all_fp.append(fp)
            all_fp = all_fp[-max_samples:]
            p["fp_all"] = all_fp
            p["fp"] = self._centroid(all_fp)
            self._save()
            self.threshold = self._auto_threshold()
        return True, None

    def reset_voice(self, pid):
        with self._lock:
            p = self.find(pid)
            if p is None:
                return False
            p["fp"] = None
            p["fp_all"] = []
            self._save()
            self.threshold = self._auto_threshold()
        return True

    @staticmethod
    def _centroid(fps):
        arr = np.asarray(fps, dtype=np.float64)
        m = arr.mean(axis=0)
        n = float(np.linalg.norm(m))
        if n < 1e-9:
            return fps[-1]
        return [round(float(x), 5) for x in (m / n)]

    def identify(self, pcm, sample_rate=16000):
        """Имя человека по голосовому отпечатку или None, если никто не подходит."""
        fp = voice_fingerprint(pcm, sample_rate)
        if fp is None:
            return None, 9.9
        with self._lock:
            best, best_d = None, 9.9
            for p in self.items:
                if not p.get("fp"):
                    continue
                d = fp_distance(fp, p["fp"])
                if d < best_d:
                    best, best_d = p, d
            if best is not None and best_d <= self.threshold:
                return best["name"], best_d
            return None, best_d
