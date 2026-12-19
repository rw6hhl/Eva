import logging
import threading
import time
from collections import deque

log = logging.getLogger("eva.monitor")

STATE_LABELS = {
    "idle": "ожидание",
    "listening": "слушаю",
    "thinking": "подготовка ответа",
    "speaking": "отвечаю",
    "receiving": "запрос получен",
    "done": "запрос выполнен",
    "ignored": "пропущен",
}


class Monitor:
    """Журнал запросов «Евы» с индикацией этапов: запрос получен → подготовка ответа → запрос выполнен."""

    def __init__(self, limit=60):
        self._lock = threading.Lock()
        self._entries = deque(maxlen=limit)
        self._seq = 0
        self._current_id = None

    def begin(self, source, raw_text, text):
        with self._lock:
            self._seq += 1
            now = time.time()
            entry = {
                "id": self._seq,
                "ts": now,
                "time": time.strftime("%H:%M:%S", time.localtime(now)),
                "source": source,
                "status": "receiving",
                "stage": "Запрос получен",
                "raw": raw_text,
                "text": text,
                "reply": "",
                "actions": [],
                "image": False,
                "ignored": False,
                "links": [],
            }
            self._entries.append(entry)
            self._current_id = entry["id"]
            return entry["id"]

    def update(self, entry_id, **fields):
        with self._lock:
            for e in self._entries:
                if e["id"] == entry_id:
                    e.update(fields)
                    return dict(e)
            return None

    def speaking(self, entry_id):
        return self.update(entry_id, status="speaking", stage="Ева отвечает")

    def finish(self, entry_id, reply="", actions=None, ignored=False, image=False):
        with self._lock:
            for e in self._entries:
                if e["id"] == entry_id:
                    e["reply"] = reply or ""
                    e["actions"] = list(actions or [])
                    e["ignored"] = bool(ignored)
                    e["image"] = bool(image)
                    if ignored:
                        e["status"] = "ignored"
                        e["stage"] = "Пропущен (нет слова «Ева»)"
                    else:
                        e["status"] = "done"
                        e["stage"] = "Запрос выполнен"
                    e["duration_ms"] = int((time.time() - e["ts"]) * 1000)
                    return dict(e)
            return None

    def clear_old(self, before_id):
        with self._lock:
            self._entries = deque([e for e in self._entries if e["id"] > before_id], maxlen=self._entries.maxlen)
            return True

    def clear(self):
        with self._lock:
            self._entries.clear()
            self._current_id = None
            return True

    def snapshot(self):
        with self._lock:
            entries = [dict(e) for e in reversed(self._entries)]
            current = None
            for e in self._entries:
                if e["id"] == self._current_id:
                    current = dict(e)
            return {"current": current, "entries": entries}

    def current(self):
        with self._lock:
            for e in self._entries:
                if e["id"] == self._current_id:
                    return dict(e)
            return None

    def state(self):
        cur = self.current()
        if cur is None:
            return {"status": "idle", "label": STATE_LABELS["idle"], "text": "", "id": None}
        return {
            "status": cur["status"],
            "label": cur.get("stage", STATE_LABELS.get(cur["status"], "")),
            "text": cur.get("text", ""),
            "id": cur["id"],
            "time": cur.get("time", ""),
        }
