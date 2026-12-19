import json
import logging
import os
import random
import re
import threading

log = logging.getLogger("eva.qa")


def split_variants(answer):
    """Варианты ответа записываются через запятую; пустые куски отбрасываются."""
    parts = [p.strip() for p in re.split(r",", answer or "") if p.strip()]
    return parts or [""]


def _norm(text):
    t = " " + (text or "").lower().replace("ё", "е") + " "
    t = re.sub(r"[.,!?;:\"'«»()]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _keys(item):
    keys = [item.get("question", "")]
    al = item.get("aliases") or []
    if isinstance(al, str):
        al = [a for a in al.split(",")]
    keys.extend(al)
    return [_norm(k) for k in keys if _norm(k)]


class QaDict:
    """Словарь вопросов и ответов: пользовательские ответы, проверяются до LLM."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self.items = []
        self._last = {}
        self._load()

    def _load(self):
        if not os.path.exists(self.path):
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"items": []}, f, ensure_ascii=False, indent=2)
            self.items = []
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("items") if isinstance(data, dict) else data
            self.items = [it for it in (items or []) if isinstance(it, dict)]
        except Exception as exc:
            log.warning("qa.json повреждён (%s), начинаю с пустого словаря", exc)
            self.items = []

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"items": self.items}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def list(self):
        with self._lock:
            return [dict(it) for it in self.items]

    def add(self, question, answer, aliases=None):
        q = (question or "").strip()
        a = (answer or "").strip()
        if not q or not a:
            return None
        if isinstance(aliases, str):
            aliases = [x.strip() for x in aliases.split(",") if x.strip()]
        with self._lock:
            for it in self.items:
                if _norm(it.get("question")) == _norm(q):
                    it["answer"] = a
                    if aliases is not None:
                        it["aliases"] = list(aliases or [])
                    self._save()
                    return dict(it)
            item = {"id": "qa" + str(int(__import__("time").time() * 1000)), "question": q, "aliases": list(aliases or []), "answer": a}
            self.items.append(item)
            self._save()
        return item

    def update(self, item_id, question=None, answer=None, aliases=None):
        with self._lock:
            for it in self.items:
                if it["id"] == item_id:
                    if question is not None:
                        it["question"] = question.strip()
                    if answer is not None:
                        it["answer"] = answer.strip()
                    if aliases is not None:
                        if isinstance(aliases, str):
                            aliases = [x.strip() for x in aliases.split(",") if x.strip()]
                        it["aliases"] = list(aliases)
                    self._save()
                    return dict(it)
        return None

    def remove(self, item_id):
        with self._lock:
            before = len(self.items)
            self.items = [it for it in self.items if it["id"] != item_id]
            self._last.pop(item_id, None)
            self._save()
            return len(self.items) < before

    def lookup(self, text):
        """Точное совпадение с вопросом или псевдонимом (без учёта регистра и пунктуации)."""
        t = _norm(text)
        if not t:
            return None
        with self._lock:
            for it in self.items:
                for k in _keys(it):
                    if k == t:
                        return it
        return None

    def pick(self, item):
        """Возвращает один из вариантов ответа (через запятую), не повторяя предыдущий подряд."""
        variants = split_variants(item.get("answer", ""))
        if len(variants) == 1:
            return variants[0]
        key = item.get("id", "")
        with self._lock:
            last = self._last.get(key, -1)
            choices = [i for i in range(len(variants)) if i != last]
            idx = random.choice(choices) if choices else random.randrange(len(variants))
            self._last[key] = idx
        return variants[idx]
