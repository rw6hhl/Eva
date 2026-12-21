"""Хранилище «Действия по команде»: голосовая фраза → действие на компьютере (command_actions.json)."""

import json
import logging
import os
import re
import threading
import time

log = logging.getLogger("eva.command_actions")

ACTION_TYPES = {
    "open_start": "Открыть меню «Пуск»",
    "press_button": "Нажать кнопку по имени",
    "open_program": "Открыть программу / файл / папку",
    "open_url": "Открыть сайт",
    "open_settings": "Открыть страницу параметров Windows",
    "press_key": "Нажать клавишу или сочетание",
    "type_text": "Напечатать текст",
    "wait": "Подождать (секунды)",
    "say": "Сказать фразу",
}


def norm_command(text):
    t = (text or "").lower().replace("ё", "е")
    t = re.sub(r"[«»\"'`„“”()]", " ", t)
    t = re.sub(r"[.,!?;:—–\-…]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


class CommandActions:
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
            log.warning("command_actions.json повреждён (%s), начинаю с пустого списка", exc)
            self.items = []

    def _save_locked(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"items": self.items}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def _clean_action(self, action):
        if not isinstance(action, dict):
            return None
        atype = str(action.get("type") or "").strip()
        if atype not in ACTION_TYPES:
            return None
        target = str(action.get("target") or "").strip()
        window = str(action.get("window") or "").strip()
        if atype in ("press_button", "open_program", "open_url", "open_settings", "press_key", "type_text", "wait", "say") and not target:
            return None
        return {"type": atype, "target": target, "window": window}

    def add(self, command, action, aid=None):
        cmd = re.sub(r"\s+", " ", (command or "").strip())
        n = norm_command(cmd)
        if not n:
            return None, "пустая команда"
        act = self._clean_action(action)
        if act is None:
            return None, "неизвестное действие или не заполнен параметр"
        now = time.time()
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
        with self._lock:
            if aid:
                for it in self.items:
                    if it.get("id") == aid:
                        it["command"] = cmd
                        it["norm"] = n
                        it["action"] = act
                        it["updated"] = stamp
                        self._save_locked()
                        return dict(it), None
            for it in self.items:
                if it.get("norm") == n and not aid:
                    it["command"] = cmd
                    it["action"] = act
                    it["updated"] = stamp
                    self._save_locked()
                    return dict(it), None
            it = {
                "id": "ca" + str(int(now * 1000)),
                "command": cmd,
                "norm": n,
                "action": act,
                "created": stamp,
                "updated": stamp,
                "count": 0,
                "last_time": "",
                "last_ts": 0,
            }
            self.items.append(it)
            if len(self.items) > self.LIMIT:
                self.items = sorted(self.items, key=lambda x: x.get("last_ts", 0), reverse=True)[: self.LIMIT]
            self._save_locked()
        log.info("Действие по команде добавлено: %r → %s %r", cmd, act["type"], act.get("target", ""))
        return dict(it), None

    def remove(self, aid):
        with self._lock:
            before = len(self.items)
            self.items = [it for it in self.items if it.get("id") != aid]
            if len(self.items) != before:
                self._save_locked()
                return True
        return False

    def clear(self):
        with self._lock:
            self.items = []
            self._save_locked()
        return True

    def list(self):
        with self._lock:
            return [dict(it) for it in self.items]

    def find(self, text):
        n = norm_command(text)
        if not n:
            return None
        with self._lock:
            for it in self.items:
                if it.get("norm") == n:
                    return dict(it)
        return None

    def mark_used(self, aid):
        now = time.time()
        stamp = time.strftime("%H:%M:%S", time.localtime(now))
        with self._lock:
            for it in self.items:
                if it.get("id") == aid:
                    it["count"] = int(it.get("count", 0)) + 1
                    it["last_ts"] = now
                    it["last_time"] = stamp
                    try:
                        self._save_locked()
                    except Exception:
                        log.debug("Не удалось сохранить command_actions.json", exc_info=True)
                    return
