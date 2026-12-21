"""Раздел «URL для ответов»: адреса сайтов (через запятую), с которых Ева берёт ответы на вопросы.

Страницы загружаются и кэшируются (TTL), текст извлекается из HTML (без внешних библиотек),
по вопросу ищутся наиболее подходящие абзацы (лексическое сходство слов) и из них формируется ответ.
Если в адресе есть {query} (или {запрос}), Ева подставляет в него текст вопроса — поиск по сайту.
"""

import html
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("eva.answer_urls")

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

MAX_URLS = 30
MAX_PAGE_BYTES = 3 * 1024 * 1024
CACHE_TTL = 1800.0

_STOP_WORDS = {
    "и", "в", "во", "не", "что", "он", "на", "я", "с", "со", "как", "а", "то", "все", "она", "так", "его",
    "но", "да", "ты", "к", "у", "же", "вы", "за", "бы", "по", "только", "ее", "мне", "было", "вот", "от",
    "меня", "еще", "нет", "о", "из", "ему", "теперь", "когда", "даже", "ну", "вдруг", "ли", "если", "уже",
    "или", "ни", "быть", "был", "него", "до", "вас", "нибудь", "опять", "уж", "вам", "ведь", "там", "потом",
    "себя", "ничего", "ей", "может", "они", "тут", "где", "есть", "надо", "ней", "для", "мы", "тебя", "их",
    "чем", "была", "сам", "чтоб", "без", "будто", "чего", "раз", "тоже", "себе", "под", "будет", "ж", "тогда",
    "кто", "этот", "того", "потому", "этого", "какой", "совсем", "ним", "здесь", "этом", "один", "почти",
    "мой", "тем", "чтобы", "нее", "сейчас", "были", "куда", "зачем", "всех", "никогда", "можно", "при",
    "наконец", "два", "об", "другой", "хоть", "после", "над", "больше", "тот", "через", "эти", "нас", "про",
    "всего", "них", "какая", "много", "разве", "сказать", "три", "эту", "моя", "впрочем", "хорошо", "свою",
    "этой", "перед", "иногда", "лучше", "чуть", "том", "нельзя", "такой", "им", "более", "всегда", "конечно",
    "всю", "между", "это", "эта", "такая", "такое", "такие", "какие", "какое",
    "сколько", "почему", "расскажи", "скажи", "пожалуйста", "ева", "нам", "ваш", "ваша",
    "ваше", "ваши", "свой", "своя", "свое", "свои", "либо", "дабы", "который", "которая",
    "которое", "которые", "которого", "которой", "которых", "которым", "которыми", "бы", "будь",
}


def _norm(text):
    t = (text or "").lower().replace("ё", "е")
    t = re.sub(r"[^а-яa-z0-9\s\-]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _stem(word):
    """Грубая основа слова: отбрасываем частые окончания (для сопоставления слов вопроса и текста)."""
    w = word
    if len(w) <= 3:
        return w
    for suf in ("иями", "ями", "ами", "ого", "его", "ому", "ему", "ими", "ыми", "иях", "ях", "ах", "ов", "ев",
                "ей", "ий", "ый", "ой", "ая", "яя", "ое", "ее", "ые", "ие", "ым", "им", "ем", "ом", "ую", "юю",
                "ию", "ия", "ья", "а", "я", "о", "е", "у", "ю", "ы", "и", "ь"):
        if len(w) - len(suf) >= 3 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def _tokens(text):
    out = []
    for w in _norm(text).split():
        if len(w) < 2 or w in _STOP_WORDS:
            continue
        out.append(_stem(w))
    return out


def html_title(raw):
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw or "")
    if not m:
        return ""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))).strip()


def clean_text(raw):
    """Грубая очистка HTML (без библиотеки): убрать скрипты/стили/комментарии/теги, вернуть текст."""
    s = raw or ""
    s = re.sub(r"(?is)<!--.*?-->", " ", s)
    s = re.sub(r"(?is)<(script|style|noscript|template|svg|canvas|iframe|object|head)\b.*?</\1\s*>", " ", s)
    s = re.sub(r"(?is)</?(p|div|br|li|ul|ol|h[1-6]|tr|td|th|table|section|article|main|header|footer|nav|aside|blockquote|pre|dt|dd|dl|figure|figcaption)\b[^>]*>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = s.replace("\u00a0", " ").replace("\u200b", "")
    s = re.sub(r"[ \t\f\v]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()


def split_blocks(text):
    """Делит текст на смысловые абзацы для поиска ответа."""
    t = text or ""
    paras = [p.strip() for p in re.split(r"\n+", t) if p and p.strip()]
    blocks = []
    for p in paras:
        if len(p) <= 900:
            if len(p) >= 30:
                blocks.append(p)
            continue
        sents = re.split(r"(?<=[.!?…])\s+", p)
        cur = ""
        for s in sents:
            if len(cur) + len(s) + 1 > 500 and cur:
                if len(cur) >= 30:
                    blocks.append(cur.strip())
                cur = ""
            cur = (cur + " " + s).strip()
        if len(cur) >= 30:
            blocks.append(cur)
    return blocks


def _valid_url(p):
    if not re.match(r"^[a-zа-я]+://", p, re.I):
        if re.match(r"^[\w.-]+\.[a-zа-я]{2,}(?::\d+)?(?:[/?#].*)?$", p, re.I):
            p = "https://" + p
        else:
            return None
    try:
        u = urllib.parse.urlparse(p)
    except Exception:
        return None
    if u.scheme.lower() not in ("http", "https") or not u.netloc:
        return None
    return p


def parse_urls(text):
    """Разбор строки «адреса через запятую/пробел» → (список нормализованных URL, список ошибок)."""
    raw = text or ""
    parts = re.split(r"[\s,;]+", raw.strip())
    urls, errors, seen = [], [], set()
    for p in parts:
        p = p.strip().strip("<>\"'«»").strip(".,;")
        if not p:
            continue
        v = _valid_url(p)
        if not v:
            errors.append("не похоже на адрес: %s" % p)
            continue
        if v not in seen:
            seen.add(v)
            urls.append(v)
    if len(urls) > MAX_URLS:
        errors.append("слишком много адресов: оставлены первые %d" % MAX_URLS)
        urls = urls[:MAX_URLS]
    return urls, errors


def _strip_echo(block, qn):
    """Убирает из блока дословную цитату вопроса (заголовок «Поиск: …» или «по запросу «…»»), чтобы эхо не считалось ответом."""
    if len(qn) < 4 or qn not in _norm(block):
        return block
    b = block
    parts = re.split(r"[:—–]\s+", b, maxsplit=1)
    if len(parts) == 2 and qn in _norm(parts[0]) and len(parts[1].strip()) >= 15:
        b = parts[1].strip()
    b = re.sub(r"[«\"']([^«»\"']{0,300})[»\"']", lambda m: " " if qn in _norm(m.group(1)) else m.group(0), b)
    return re.sub(r"\s+", " ", b).strip()


class AnswerUrls:
    """Хранилище списка URL (answer_urls.json) и ответы по ним."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self.urls = []
        self.updated = ""
        self._cache = {}  # url -> {"ts", "ok", "error", "title", "text", "status"}
        self._load()

    def _load(self):
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            urls = data.get("urls") if isinstance(data, dict) else data
            self.urls = [u for u in (urls or []) if isinstance(u, str)]
            self.updated = str(data.get("updated") or "") if isinstance(data, dict) else ""
        except Exception as exc:
            log.warning("answer_urls.json повреждён (%s), начинаю с пустого списка", exc)
            self.urls = []

    def _save_locked(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"urls": self.urls, "updated": self.updated}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def list(self):
        with self._lock:
            return list(self.urls)

    def text(self):
        return ", ".join(self.list())

    def set_from_text(self, text):
        """Сохраняет список из строки «адреса через запятую». Возвращает (ok, urls, errors)."""
        urls, errors = parse_urls(text)
        with self._lock:
            self.urls = urls
            self.updated = time.strftime("%Y-%m-%d %H:%M:%S")
            self._save_locked()
        self._cache.clear()
        log.info("Список URL для ответов обновлён: %d", len(urls))
        return True, list(urls), errors

    def add_urls(self, text):
        """Добавляет адреса к текущему списку. Возвращает (urls, errors)."""
        cur, errors = parse_urls(self.text() + ", " + (text or ""))
        with self._lock:
            self.urls = cur
            self.updated = time.strftime("%Y-%m-%d %H:%M:%S")
            self._save_locked()
        return list(cur), errors

    def clear(self):
        with self._lock:
            self.urls = []
            self.updated = time.strftime("%Y-%m-%d %H:%M:%S")
            self._save_locked()
        self._cache.clear()

    def remove_url(self, fragment):
        """Удаляет адреса, содержащие fragment (без учёта https:// и регистра). Возвращает список удалённых."""
        frag = (fragment or "").strip().strip("<>\"'«»").lower()
        frag = re.sub(r"^https?://", "", frag).rstrip("/")
        if not frag:
            return []
        removed = []
        with self._lock:
            keep = []
            for u in self.urls:
                bare = re.sub(r"^https?://", "", u.lower()).rstrip("/")
                if frag in bare:
                    removed.append(u)
                else:
                    keep.append(u)
            if removed:
                self.urls = keep
                self.updated = time.strftime("%Y-%m-%d %H:%M:%S")
                self._save_locked()
        for u in removed:
            self._cache.pop(u, None)
        return removed

    # ---------- загрузка ----------
    def _fetch(self, url, timeout=12.0, use_cache=True):
        now = time.time()
        with self._lock:
            c = self._cache.get(url)
            if use_cache and c and now - c["ts"] < CACHE_TTL:
                return c
        rec = {"ts": now, "ok": False, "error": "", "title": "", "text": "", "status": 0, "url": url}
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": USER_AGENT,
                "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.8",
            })
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                rec["status"] = getattr(resp, "status", 200) or 200
                raw = resp.read(MAX_PAGE_BYTES)
                ctype = (resp.headers.get("Content-Type") or "").lower()
                charset = "utf-8"
                m = re.search(r"charset=([\w\-]+)", ctype)
                if m:
                    charset = m.group(1)
                else:
                    m2 = re.search(rb'(?i)<meta[^>]+charset=["\']?([\w\-]+)', raw[:4096])
                    if m2:
                        charset = m2.group(1).decode("ascii", "ignore")
                try:
                    text = raw.decode(charset, errors="replace")
                except Exception:
                    text = raw.decode("utf-8", errors="replace")
                if "html" in ctype or "<html" in text[:2000].lower() or "<!doctype html" in text[:200].lower():
                    rec["title"] = html_title(text)
                    rec["text"] = clean_text(text)
                else:
                    rec["title"] = urllib.parse.urlparse(url).netloc or url
                    rec["text"] = re.sub(r"\n\s*\n+", "\n", text).strip()
                rec["ok"] = bool(rec["text"])
                if not rec["ok"]:
                    rec["error"] = "на странице не нашлось текста"
        except urllib.error.HTTPError as exc:
            rec["status"] = exc.code
            rec["error"] = "HTTP %s" % exc.code
        except Exception as exc:
            rec["error"] = str(exc)
        with self._lock:
            self._cache[url] = rec
        return rec

    def check(self, url, timeout=12.0):
        """Проверка одного адреса (без кэша)."""
        if "{query}" in url or "{запрос}" in url:
            return True, {"url": url, "title": "шаблон поиска по сайту", "chars": 0, "error": "", "status": 0}
        rec = self._fetch(url, timeout=timeout, use_cache=False)
        return rec.get("ok", False), {"url": url, "title": rec.get("title", ""), "chars": len(rec.get("text", "")),
                                      "error": rec.get("error", ""), "status": rec.get("status", 0)}

    # ---------- поиск ответа ----------
    def _score_block(self, q_tokens, b_tokens):
        if not b_tokens or not q_tokens:
            return 0.0
        bset = set(b_tokens)
        long_bt = [b for b in bset if len(b) >= 4]
        hit = 0
        for t in q_tokens:
            if t in bset:
                hit += 1
                continue
            if len(t) >= 4:
                for bt in long_bt:
                    if bt.startswith(t) or t.startswith(bt):
                        hit += 1
                        break
        if hit == 0:
            return 0.0
        return hit / float(len(q_tokens)) + 0.02 * min(len(bset), 50) / 50.0

    def answer(self, query, timeout=12.0):
        """Ищет ответ на вопрос в текстах страниц списка URL.

        Возвращает {"ok": bool, "reply": str, "url": str, "title": str, "snippet": str, "pages": [...], "error": str}.
        """
        q = (query or "").strip(" ?!.,;:")
        if not q:
            return {"ok": False, "reply": "Задайте вопрос — поищу ответ на сохранённых сайтах.", "url": "", "title": "", "snippet": "", "pages": [], "error": "пустой вопрос"}
        urls = self.list()
        if not urls:
            return {"ok": False, "reply": "", "url": "", "title": "", "snippet": "", "pages": [], "error": "список URL пуст"}
        q_tokens = _tokens(q)
        if not q_tokens:
            q_tokens = [w for w in _norm(q).split() if w]
        qn = _norm(q)
        quoted = urllib.parse.quote_plus(q)
        pages, best = [], None
        for u in urls:
            fetch_url = u.replace("{query}", quoted).replace("{запрос}", quoted)
            rec = self._fetch(fetch_url, timeout=timeout)
            pages.append({"url": fetch_url, "ok": rec.get("ok", False), "title": rec.get("title", ""),
                          "chars": len(rec.get("text", "")), "error": rec.get("error", "")})
            if not rec.get("ok"):
                continue
            blocks = split_blocks(rec.get("text", ""))
            for b in blocks:
                be = _strip_echo(b, qn)
                nb = _norm(be)
                if len(qn) >= 4 and qn in nb:
                    # вопрос остался внутри блока без разделителя — оцениваем только остаток
                    nb = nb.replace(qn, " ", 1).strip()
                    if len(nb) < 20:
                        continue
                sc = self._score_block(q_tokens, _tokens(nb))
                if sc <= 0:
                    continue
                if best is None or sc > best[0] + 1e-9:
                    best = (sc, fetch_url, rec.get("title", ""), be)
        if best is None:
            good = [p for p in pages if p["ok"]]
            if not good:
                err = "; ".join("%s — %s" % (p["url"], p["error"] or "нет доступа") for p in pages[:3])
                return {"ok": False, "reply": "Сайты из раздела «URL для ответов» не открылись: %s." % err,
                        "url": "", "title": "", "snippet": "", "pages": pages, "error": "страницы недоступны"}
            return {"ok": False, "reply": "На сохранённых сайтах не нашлось ответа на вопрос «%s»." % q,
                    "url": "", "title": "", "snippet": "", "pages": pages, "error": "нет совпадений"}
        sc, url, title, block = best
        snippet = block if len(block) <= 450 else (block[:447].rstrip() + "…")
        return {"ok": True, "reply": snippet, "url": url, "title": title, "snippet": snippet,
                "pages": pages, "error": "", "score": round(sc, 3)}
