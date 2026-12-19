import html
import logging
import re
import time
import urllib.parse
import urllib.request

log = logging.getLogger("eva.websearch")

DDG_HTML = "https://html.duckduckgo.com/html/"
DDG_LITE = "https://lite.duckduckgo.com/lite/"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def _get(url, timeout=15.0):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _clean(text):
    text = re.sub(r"<[^>]+>", "", text or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _decode_ddg(href):
    url = html.unescape(href or "")
    if url.startswith("//"):
        url = "https:" + url
    if "uddg=" in url:
        try:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            if q.get("uddg"):
                return q["uddg"][0]
        except Exception:
            pass
    return url


class WebSearch:
    """Поиск ссылок на онлайн-ресурсы через DuckDuckGo (HTML и Lite) с повторами."""

    def __init__(self, cfg):
        ws = (cfg or {}).get("websearch", {})
        self.enabled = bool(ws.get("enabled", True))
        self.limit = int(ws.get("limit", 8))
        self.timeout = float(ws.get("timeout_s", 15))

    def available(self):
        return self.enabled

    @staticmethod
    def _add(res, seen, url, title, snippet=""):
        url = (url or "").strip()
        if url.startswith("//"):
            url = "https:" + url
        if not url.startswith("http") or "duckduckgo.com" in url:
            return
        if url in seen:
            return
        seen.add(url)
        res.append({
            "title": _clean(title) or url,
            "url": url,
            "snippet": _clean(snippet),
            "page": "",
        })

    def _search_ddg_html(self, query, limit):
        url = DDG_HTML + "?" + urllib.parse.urlencode({"q": query, "kl": "ru-ru"})
        page = _get(url, self.timeout)
        res, seen = [], set()
        chunks = re.split(r'(?=<div[^>]+class="[^"]*result__body)', page)
        for blk in chunks[1:]:
            m = re.search(r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', blk, re.S)
            if not m:
                continue
            link = _decode_ddg(m.group(1))
            sn = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', blk, re.S)
            self._add(res, seen, link, m.group(2), sn.group(1) if sn else "")
            if len(res) >= limit:
                break
        return res

    def _search_ddg_lite(self, query, limit):
        url = DDG_LITE + "?" + urllib.parse.urlencode({"q": query})
        page = _get(url, self.timeout)
        res, seen = [], set()
        chunks = re.split(r"(?=<a[^>]+class=['\"]result-link['\"])", page)
        for blk in chunks[1:]:
            m = re.search(r"<a[^>]+class=['\"]result-link['\"][^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", blk, re.S)
            if not m:
                m = re.search(r"<a[^>]+href=\"([^\"]+)\"[^>]+class=['\"]result-link['\"][^>]*>(.*?)</a>", blk, re.S)
            if not m:
                continue
            link = _decode_ddg(m.group(1))
            sn = re.search(r"class=['\"]result-snippet['\"][^>]*>(.*?)</td>", blk, re.S)
            self._add(res, seen, link, m.group(2), sn.group(1) if sn else "")
            if len(res) >= limit:
                break
        return res

    def search(self, query, limit=None):
        """Возвращает список {title, url, snippet} — до limit результатов; [] при неудаче."""
        if not self.enabled:
            return []
        q = (query or "").strip()
        if not q:
            return []
        try:
            limit = max(1, min(20, int(limit or self.limit)))
        except Exception:
            limit = 8
        for attempt in range(3):
            for fn in (self._search_ddg_html, self._search_ddg_lite):
                try:
                    res = fn(q, limit)
                except Exception as exc:
                    log.warning("Поиск (%r) через %s: %s", q, fn.__name__, exc)
                    res = []
                if res:
                    return res
            time.sleep(1.5)
        return []
