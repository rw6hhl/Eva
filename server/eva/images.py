import io
import json
import logging
import re
import time
import urllib.parse
import urllib.request

log = logging.getLogger("eva.images")

WIKI_API = "https://ru.wikipedia.org/w/api.php"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "EvaAssistant/0.5 (local voice assistant)"


def clean_topic(query):
    """Убирает служебные слова «фото», «видео», «картинку» из темы запроса."""
    t = re.sub(r"(?i)\b(видео|видеоролик|ролик|клип|картинку|картинка|фото|фотографию|изображение)\b", " ", query or "")
    t = re.sub(r"\s+", " ", t).strip(" ?!.,")
    return t or (query or "").strip(" ?!.,")


def _get(url, timeout=20.0):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


class Images:
    """Фото и видео по запросу из Википедии (Викисклад), приводятся к квадратному кадру для окна ответов."""

    def __init__(self, cfg):
        im = cfg.get("images", {})
        self.enabled = bool(im.get("enabled", True))
        self.width = int(im.get("width", 240))
        self.height = int(im.get("height", 240))
        try:
            from PIL import Image
            self.Image = Image
        except Exception as exc:
            self.Image = None
            log.warning("Pillow недоступен: %s", exc)

    def available(self):
        return self.enabled and self.Image is not None

    def resolve_topic(self, query):
        """Подбирает статью Википедии: если «слона» → «Слон» (форма слова), пробуем сократить окончание."""
        q = (query or "").strip()
        if not q:
            return q
        cands = [q]
        low = q.lower()
        for end in ("ами", "ями", "ого", "его", "ому", "ему", "ах", "ях", "ов", "ев", "ой", "ей", "а", "я", "у", "ю", "ы", "и", "е", "о", "ь"):
            if low.endswith(end) and len(low) - len(end) >= 3:
                stem = q[: len(q) - len(end)]
                cands.append(stem)
                if end in ("а", "я", "у", "ю", "ы", "и", "е"):
                    cands.append(stem + "а")
                    cands.append(stem + "я")
                break
        for c in cands:
            params = urllib.parse.urlencode({
                "action": "query", "format": "json", "titles": c, "redirects": 1,
                "prop": "pageimages", "piprop": "thumbnail", "pithumbsize": 480,
            })
            try:
                data = json.loads(_get(WIKI_API + "?" + params).decode("utf-8"))
                pages = (data.get("query") or {}).get("pages") or {}
                for page in pages.values():
                    if page.get("missing") is None and (page.get("thumbnail") or {}).get("source"):
                        return c
            except Exception as exc:
                log.debug("resolve_topic(%r): %s", c, exc)
        return q

    def fetch_topic_image(self, query):
        """Возвращает (jpeg_bytes, title) или (None, текст_ошибки)."""
        params = urllib.parse.urlencode({
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrsearch": query,
            "gsrlimit": 1,
            "prop": "pageimages",
            "piprop": "thumbnail",
            "pithumbsize": 480,
        })
        try:
            data = json.loads(_get(WIKI_API + "?" + params).decode("utf-8"))
            pages = (data.get("query") or {}).get("pages") or {}
            thumb = None
            title = None
            for page in pages.values():
                title = page.get("title")
                thumb = (page.get("thumbnail") or {}).get("source")
            if not thumb:
                return None, "картинка не найдена"
            return _get(thumb), title or query
        except Exception as exc:
            log.warning("Ошибка загрузки картинки: %s", exc)
            return None, "интернет недоступен или картинка не найдена"

    def fetch_topic_video(self, query):
        """Ищет видео (ogg/webm/mp4) на Викискладе по теме. Возвращает (url, title) или (None, None)."""
        topic = clean_topic(query)
        params = urllib.parse.urlencode({
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrsearch": "%s filetype:video" % topic,
            "gsrnamespace": 6,
            "gsrlimit": 3,
            "prop": "videoinfo",
            "viprop": "url",
        })
        try:
            data = json.loads(_get(COMMONS_API + "?" + params).decode("utf-8"))
            pages = (data.get("query") or {}).get("pages") or {}
            best = None
            for page in pages.values():
                vinfo = (page.get("videoinfo") or [{}])[0]
                url = vinfo.get("url")
                if url and url.lower().split("?")[0].endswith((".ogv", ".ogg", ".webm", ".mp4")):
                    t = (page.get("title") or query).replace("File:", "").strip()
                    t = re.sub(r"\.(webm|ogv|ogg|mp4)$", "", t, flags=re.I).strip()
                    best = (url, t or query)
                    break
            if best:
                return best
        except Exception as exc:
            log.debug("Поиск видео на Викискладе: %s", exc)
        return None, None

    def search_photo_links(self, topic, limit=10):
        """Ищет на Викискладе ссылки на фотографии по теме.
        Возвращает список словарей {title, url, page, mime} (до limit штук)."""
        topic = clean_topic(topic or "")
        if not topic:
            return []
        try:
            limit = max(1, min(20, int(limit)))
        except Exception:
            limit = 10
        queries = [topic]
        resolved = self.resolve_topic(topic)
        if resolved and resolved.lower() != topic.lower():
            queries.append(resolved)
        for query in queries:
            params = urllib.parse.urlencode({
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrsearch": "%s filetype:bitmap" % query,
                "gsrnamespace": 6,
                "gsrlimit": limit,
                "prop": "imageinfo",
                "iiprop": "url|mime",
                "iiurlwidth": 960,
            })
            data = None
            for attempt in range(4):
                try:
                    data = json.loads(_get(COMMONS_API + "?" + params).decode("utf-8"))
                except Exception as exc:
                    log.warning("Поиск ссылок на фото (%r), попытка %d: %s", query, attempt + 1, exc)
                    data = None
                if isinstance(data, dict) and not data.get("error"):
                    break
                if isinstance(data, dict) and data.get("error"):
                    log.debug("Викисклад занят (%s) — повторяю запрос", data["error"].get("code"))
                data = None
                time.sleep(2.0)
            if data is None:
                continue
            pages = (data.get("query") or {}).get("pages") or {}
            items = sorted(pages.values(), key=lambda p: p.get("index", 0))
            res = []
            seen = set()
            for page in items:
                ii = (page.get("imageinfo") or [{}])[0]
                mime = (ii.get("mime") or "").lower()
                if not mime.startswith("image/"):
                    continue
                url = (ii.get("thumburl") or ii.get("url") or "").split("?")[0]
                if not url or url in seen:
                    continue
                seen.add(url)
                title = (page.get("title") or "").replace("File:", "", 1).strip()
                res.append({
                    "title": title,
                    "url": url,
                    "page": (ii.get("descriptionurl") or "").split("?")[0],
                    "mime": mime,
                })
                if len(res) >= limit:
                    break
            if res:
                return res
        return []

    def prepare_jpeg(self, jpeg_bytes, size=360):
        """Сводит картинку к квадрату size x size (для окна ответов панели): возвращает JPEG-байты или исходные байты при ошибке."""
        if self.Image is None:
            return jpeg_bytes
        try:
            im = self.Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
            scale = min(size / im.width, size / im.height)
            nw = max(1, int(im.width * scale))
            nh = max(1, int(im.height * scale))
            im = im.resize((nw, nh), self.Image.LANCZOS)
            canvas = self.Image.new("RGB", (size, size), (0, 0, 0))
            canvas.paste(im, ((size - nw) // 2, (size - nh) // 2))
            out = io.BytesIO()
            canvas.save(out, format="JPEG", quality=85)
            return out.getvalue()
        except Exception as exc:
            log.warning("Не удалось подготовить картинку для панели: %s", exc)
            return jpeg_bytes

    def to_rgb565(self, jpeg_bytes):
        Image = self.Image
        im = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
        scale = min(self.width / im.width, self.height / im.height)
        nw = max(1, int(im.width * scale))
        nh = max(1, int(im.height * scale))
        im = im.resize((nw, nh), Image.LANCZOS)
        canvas = Image.new("RGB", (self.width, self.height), (0, 0, 0))
        canvas.paste(im, ((self.width - nw) // 2, (self.height - nh) // 2))
        raw = canvas.tobytes()
        out = bytearray(self.width * self.height * 2)
        j = 0
        for i in range(0, len(raw), 3):
            r = raw[i]
            g = raw[i + 1]
            b = raw[i + 2]
            v = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
            out[j] = (v >> 8) & 0xFF
            out[j + 1] = v & 0xFF
            j += 2
        return bytes(out)
