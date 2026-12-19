import json
import logging
import os
import re
import threading
import time

log = logging.getLogger("eva.unknown")


def _norm(text):
    t = " " + (text or "").lower().replace("ё", "е") + " "
    t = re.sub(r"[.,!?;:\"'«»()]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


class UnknownQuestions:
    """Непонятные вопросы (Ева не смогла уверенно ответить) — файл unknown.json в папке проекта."""

    LIMIT = 300

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self.items = []
        self._load()

    def _load(self):
        if not os.path.exists(self.path):
            self.items = []
            with self._lock:
                self._save_locked()
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("items") if isinstance(data, dict) else data
            self.items = [it for it in (items or []) if isinstance(it, dict)]
        except Exception as exc:
            log.warning("unknown.json повреждён (%s), начинаю с пустого списка", exc)
            self.items = []

    def _save_locked(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"items": self.items}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def add(self, question, source="", reply=""):
        q = re.sub(r"\s+", " ", (question or "").strip())
        n = _norm(q)
        if not n:
            return None
        now = time.time()
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
        with self._lock:
            for it in self.items:
                if it.get("norm") == n:
                    it["count"] = int(it.get("count", 1)) + 1
                    it["last_ts"] = now
                    it["last_time"] = stamp
                    it["reply"] = reply or it.get("reply", "")
                    if source:
                        it["source"] = source
                    self._save_locked()
                    return dict(it)
            it = {
                "id": "uq" + str(int(now * 1000)),
                "question": q,
                "norm": n,
                "source": source,
                "reply": reply or "",
                "count": 1,
                "first_time": stamp,
                "last_time": stamp,
                "last_ts": now,
            }
            self.items.append(it)
            if len(self.items) > self.LIMIT:
                self.items = sorted(self.items, key=lambda x: x.get("last_ts", 0), reverse=True)[: self.LIMIT]
            self._save_locked()
        log.info("Непонятный вопрос записан: %r", q)
        return dict(it)

    def list(self):
        with self._lock:
            items = sorted(self.items, key=lambda x: x.get("last_ts", 0), reverse=True)
            return [dict(it) for it in items]

    def get(self, uid):
        with self._lock:
            for it in self.items:
                if it.get("id") == uid:
                    return dict(it)
        return None

    def remove(self, uid):
        with self._lock:
            before = len(self.items)
            self.items = [it for it in self.items if it.get("id") != uid]
            if len(self.items) != before:
                self._save_locked()
                return True
        return False

    def remove_by_text(self, text):
        n = _norm(text)
        with self._lock:
            before = len(self.items)
            self.items = [it for it in self.items if it.get("norm") != n]
            if len(self.items) != before:
                self._save_locked()
                return True
        return False

    def clear(self):
        with self._lock:
            self.items = []
            self._save_locked()
        return True
