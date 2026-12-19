import json
import logging
import re
import time
import urllib.parse
import urllib.request

log = logging.getLogger("eva.weather")

GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
USER_AGENT = "EvaAssistant/0.9 (local voice assistant)"

WMO = {
    0: "ясно", 1: "ясно", 2: "малооблачно", 3: "облачно",
    45: "туман", 48: "туман с изморозью",
    51: "морось", 53: "морось", 55: "морось",
    56: "ледяная морось", 57: "ледяная морось",
    61: "небольшой дождь", 63: "дождь", 65: "сильный дождь",
    66: "ледяной дождь", 67: "ледяной дождь",
    71: "небольшой снег", 73: "снег", 75: "сильный снег", 77: "снежные зёрна",
    80: "небольшой ливень", 81: "ливень", 82: "сильный ливень",
    85: "снегопад", 86: "сильный снегопад",
    95: "гроза", 96: "гроза с градом", 99: "сильная гроза с градом",
}

CITY_FIX = {
    "питер": "Санкт-Петербург", "петербург": "Санкт-Петербург", "спб": "Санкт-Петербург",
    "ростов": "Ростов-на-Дону", "нижний": "Нижний Новгород", "екатеринбург": "Екатеринбург",
}

CARDINALS = ["северный", "северо-восточный", "восточный", "юго-восточный", "южный", "юго-западный", "западный", "северо-западный"]


def _get_json(url, timeout=10.0):
    last = None
    for _ in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            last = exc
            time.sleep(0.5)
    raise last


def _cardinal(deg):
    if deg is None:
        return ""
    return CARDINALS[int((float(deg) % 360 + 22.5) // 45) % 8]


def _t(val):
    if val is None:
        return "—"
    return "%d°C" % int(round(float(val)))


class Weather:
    """Погода с open-meteo.com (геокодинг города + текущая погода и прогноз на 3 дня), кэш 10 минут."""

    def __init__(self, cfg):
        wc = cfg.get("weather", {})
        self.enabled = bool(wc.get("enabled", True))
        self.default_city = (wc.get("default_city") or "Москва").strip()
        self.cache_ttl = float(wc.get("cache_ttl_s", 600))
        self._geo_cache = {}
        self._forecast_cache = {}

    def available(self):
        return self.enabled

    @staticmethod
    def _city_forms(place):
        """Падежные формы («в Мурманске» → «Мурманск», «в Казани» → «Казань»)."""
        p = (place or "").strip().lower()
        out = [p]
        special = [
            ("ии", ["ия"]), ("ани", ["ань", "ан"]), ("ине", ["ин", "ина"]),
            ("еве", ["ев"]), ("нске", ["нск"]), ("цке", ["цк"]), ("ске", ["ск"]),
        ]
        for end, reps in special:
            if p.endswith(end) and len(p) > len(end) + 2:
                for r in reps:
                    out.append(p[: len(p) - len(end)] + r)
        for end in ("е", "и", "у", "ы", "а", "я", "ой", "ей", "ом", "ем", "ь"):
            if p.endswith(end) and len(p) > len(end) + 2:
                stem = p[: len(p) - len(end)]
                out.append(stem)
                if end in ("е", "и", "у", "ы"):
                    out.append(stem + "а")
                    out.append(stem + "ь")
        for k, v in CITY_FIX.items():
            if p == k or p.startswith(k + " "):
                out.insert(0, v)
        seen, res = set(), []
        for x in out:
            x = x.strip()
            if x and x not in seen:
                seen.add(x)
                res.append(x)
        return res

    def _lookup(self, name):
        key = name.lower().replace("ё", "е")
        now = time.time()
        hit = self._geo_cache.get(key)
        if hit and now - hit[0] < 86400:
            return hit[1], hit[2]
        params = urllib.parse.urlencode({"name": name, "count": 3, "language": "ru", "format": "json"})
        data = _get_json(GEO_URL + "?" + params)
        results = data.get("results") or []
        if not results:
            return None, False
        best = None
        for r in results:
            nm = (r.get("name") or "").lower().replace("ё", "е")
            if nm == key:
                best = r
                break
        if best is None:
            for r in results:
                nm = (r.get("name") or "").lower().replace("ё", "е")
                if (r.get("country_code") or "").upper() == "RU" and nm.startswith(key[:3]):
                    best = r
                    break
        best = best or results[0]
        nm = (best.get("name") or "").lower().replace("ё", "е")
        exact = nm == key
        info = {
            "name": best.get("name") or name,
            "lat": best.get("latitude"),
            "lon": best.get("longitude"),
            "country": best.get("country") or "",
            "timezone": best.get("timezone") or "auto",
        }
        self._geo_cache[key] = (now, info, exact)
        return info, exact

    def _nominatim(self, city):
        """Резервный геокодер (OSM Nominatim) для русских названий, которые open-meteo не находит точно."""
        now = time.time()
        key = "osm:" + (city or "").strip().lower()
        hit = self._geo_cache.get(key)
        if hit and now - hit[0] < 86400:
            return hit[1]
        params = urllib.parse.urlencode({"q": city, "format": "json", "limit": 1, "accept-language": "ru"})
        req = urllib.request.Request("https://nominatim.openstreetmap.org/search?" + params,
                                     headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if not data:
            return None
        r = data[0]
        name = (r.get("display_name") or city).split(",")[0].strip() or city.strip().capitalize()
        info = {"name": name, "lat": float(r["lat"]), "lon": float(r["lon"]), "country": "", "timezone": "auto"}
        self._geo_cache[key] = (now, info)
        return info

    def _geo(self, city):
        fallback = None
        for cand in self._city_forms(city):
            info, exact = self._lookup(cand)
            if info and exact:
                return info
            if info and fallback is None:
                fallback = info
        try:
            for cand in self._city_forms(city):
                info = self._nominatim(cand)
                if info:
                    return info
        except Exception as exc:
            log.debug("Nominatim (%s): %s", city, exc)
        return fallback

    def _forecast(self, geo, days=3):
        key = (geo["lat"], geo["lon"], days)
        now = time.time()
        hit = self._forecast_cache.get(key)
        if hit and now - hit[0] < self.cache_ttl:
            return hit[1]
        params = urllib.parse.urlencode({
            "latitude": geo["lat"],
            "longitude": geo["lon"],
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m,wind_direction_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "timezone": geo.get("timezone") or "auto",
            "forecast_days": days,
            "wind_speed_unit": "ms",
        })
        data = _get_json(FORECAST_URL + "?" + params)
        self._forecast_cache[key] = (now, data)
        return data

    def _now_text(self, data):
        cur = data.get("current") or {}
        code = cur.get("weather_code")
        desc = WMO.get(int(code), "переменная облачность") if code is not None else "нет данных"
        parts = ["сейчас %s, %s" % (_t(cur.get("temperature_2m")), desc)]
        feels = cur.get("apparent_temperature")
        temp = cur.get("temperature_2m")
        if feels is not None and temp is not None and abs(float(feels) - float(temp)) >= 2:
            parts.append("ощущается как %s" % _t(feels))
        if cur.get("relative_humidity_2m") is not None:
            parts.append("влажность %d%%" % int(cur["relative_humidity_2m"]))
        if cur.get("wind_speed_10m") is not None:
            wind = "ветер %.1f м/с" % float(cur["wind_speed_10m"])
            card = _cardinal(cur.get("wind_direction_10m"))
            if card:
                wind += ", %s" % card
            parts.append(wind)
        daily = data.get("daily") or {}
        try:
            tmax = daily.get("temperature_2m_max", [None])[0]
            tmin = daily.get("temperature_2m_min", [None])[0]
            if tmax is not None or tmin is not None:
                parts.append("днём %s, ночью %s" % (_t(tmax), _t(tmin)))
        except Exception:
            pass
        return ", ".join(parts)

    def forecast(self, city=None, days=3):
        """Словарь: {'ok', 'city', 'now', 'days':[...], 'error'}."""
        place = (city or self.default_city or "Москва").strip()
        try:
            geo = self._geo(place)
        except Exception as exc:
            log.warning("Геокодинг open-meteo (%s): %s", place, exc)
            return {"ok": False, "city": place, "error": "сервис open-meteo.com недоступен"}
        if not geo:
            return {"ok": False, "city": place, "error": "город не найден"}
        try:
            data = self._forecast(geo, days)
        except Exception as exc:
            log.warning("Прогноз open-meteo (%s): %s", place, exc)
            return {"ok": False, "city": geo["name"], "error": "сервис open-meteo.com недоступен"}
        daily = data.get("daily") or {}
        dates = daily.get("time") or []
        out_days = []
        for i in range(min(days, len(dates))):
            try:
                tmax = (daily.get("temperature_2m_max") or [])[i]
                tmin = (daily.get("temperature_2m_min") or [])[i]
                code = (daily.get("weather_code") or [])[i]
            except Exception:
                continue
            pr = daily.get("precipitation_probability_max") or []
            out_days.append({
                "date": dates[i],
                "label": {0: "сегодня", 1: "завтра", 2: "послезавтра"}.get(i, dates[i]),
                "max": _t(tmax),
                "min": _t(tmin),
                "desc": WMO.get(int(code), "—") if code is not None else "—",
                "precip": pr[i] if i < len(pr) else None,
            })
        return {
            "ok": True,
            "city": geo["name"],
            "now": self._now_text(data),
            "days": out_days,
            "source": "open-meteo.com",
            "time": time.strftime("%H:%M", time.localtime()),
        }

    def answer(self, text, city_hint=None):
        """Ответ на запрос погоды («какая погода в Мурманске завтра»); None, если это не о погоде."""
        if not self.enabled:
            return None
        low = (text or "").lower().replace("ё", "е")
        keys = ("погод", "температур", "градус", "дождь", "снег", "ветер", "ветер", "осадк")
        if not any(k in low for k in keys):
            return None
        # не перехватываем «какой год/дата/месяц» и прочие бытовые вопросы
        if re.search(r"(какой (сейчас |сегодня )?год|какая (сегодня )?дата|какое сегодня число|какой (сейчас )?месяц)", low):
            return None
        when = "сейчас"
        day_idx = 0
        if "послезавтра" in low or "после завтра" in low:
            when, day_idx = "послезавтра", 2
        elif "завтра" in low:
            when, day_idx = "завтра", 1
        elif "сегодня" in low:
            when, day_idx = "сегодня", 0
        place = (city_hint or "").strip()
        if not place:
            m = re.search(r"\bв\s+([а-яa-z][а-яa-z\-]+)", low)
            if m:
                place = m.group(1).strip("?!.,")
        if place:
            place = re.sub(r"^(городе|город|посёлке|поселке|селе|деревне)\s+", "", place).strip()
        res = self.forecast(place or self.default_city, days=3)
        if not res.get("ok"):
            if "не найден" in (res.get("error") or ""):
                return "Город «%s» не нашла. Попробуйте назвать другой." % (place or self.default_city)
            return "Погоду не смогла узнать: %s." % (res.get("error") or "нет связи")
        city = res["city"]
        days = res.get("days") or []
        if when in ("сегодня", "завтра", "послезавтра"):
            for i, d in enumerate(days):
                if i == day_idx:
                    line = "%s в городе %s: %s, днём %s, ночью %s" % (when.capitalize(), city, d.get("desc") or "—", d.get("max"), d.get("min"))
                    if d.get("precip") is not None:
                        line += ", вероятность осадков %d%%" % int(d["precip"])
                    if day_idx == 0:
                        line += ". Сейчас: %s" % res["now"]
                    return line + ". Источник: open-meteo.com."
        return "Погода в городе %s: %s. Источник: open-meteo.com." % (city, res["now"])
