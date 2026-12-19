import json
import logging
import os
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from .config import ROOT

log = logging.getLogger("eva.plugs")

NORMS = {
    "люстра": "люстра", "люстры": "люстра",
    "свет": "свет", "светильник": "светильник",
    "лампа": "лампа", "лампу": "лампа", "лампы": "лампа",
    "розетка": "розетка", "розетку": "розетка", "розетки": "розетка",
    "вентилятор": "вентилятор",
    "обогреватель": "обогреватель", "обогрев": "обогреватель",
    "гирлянда": "гирлянда",
    "чайник": "чайник",
    "телевизор": "телевизор",
    "кофеварка": "кофеварка",
    "увлажнитель": "увлажнитель",
    "кондиционер": "кондиционер",
}

OFF_WORDS = ("выключи", "выключай", "отключи", "погаси", "заверши")
ON_WORDS = ("включи", "включай", "зажги", "вруби", "подключи")
STATUS_WORDS = ("состояние", "статус", "включена ли", "включён ли", "работает ли", "какая")


def normalize_name(text):
    t = text.lower().replace("ё", "е")
    src = NORMS
    out = t
    for k in sorted(src.keys(), key=len, reverse=True):
        out = out.replace(k, src[k])
    words = [w for w in out.replace(",", " ").replace(".", " ").split() if w]
    stop = {"мой", "моя", "мое", "мои", "в", "во", "на", "у", "и", "мне", "про", "эту", "этот", "это", "пожалуйста"}
    uniq = []
    for w in words:
        if w not in stop and w not in uniq:
            uniq.append(w)
    return " ".join(uniq)


class VirtualDevice:
    """Виртуальная розетка для проверки логики без железа."""

    def __init__(self, rec):
        self.rec = rec

    def get_state(self):
        return bool(self.rec.get("state", False))

    def set_state(self, on):
        self.rec["state"] = bool(on)
        return self.rec["state"]


class TasmotaDevice:
    """Розетка на прошивке Tasmota: HTTP http://IP/cm?cmnd=Power+ON|OFF|TOGGLE (локальная сеть)."""

    def __init__(self, rec, timeout=4.0):
        self.rec = rec
        self.timeout = timeout
        self.host = rec.get("host", "").strip()
        if self.host.startswith("http://"):
            self.host = self.host[7:]
        if self.host.startswith("https://"):
            self.host = self.host[8:]
        self.host = self.host.rstrip("/")

    def _cmnd(self, cmd):
        url = "http://%s/cm?cmnd=%s" % (self.host, cmd)
        r = httpx.get(url, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def get_state(self):
        try:
            data = self._cmnd("Power")
            val = str(data.get("POWER", data.get("POWER1", "OFF"))).upper()
            return val == "ON"
        except Exception as exc:
            log.warning("Tasmota %s: нет связи (%s)", self.rec.get("name"), exc)
            return None

    def set_state(self, on):
        try:
            self._cmnd("Power+ON" if on else "Power+OFF")
            time.sleep(0.2)
            return self.get_state()
        except Exception as exc:
            log.warning("Tasmota %s: ошибка управления (%s)", self.rec.get("name"), exc)
            return None


class TuyaDevice:
    """Розетка Tuya/Smart Life через локальный протокол (tinytuya, ключи из личной учётной записи Tuya IoT)."""

    def __init__(self, rec):
        self.rec = rec
        self._dev = None
        try:
            import tinytuya
            self._tinytuya = tinytuya
        except Exception as exc:
            self._tinytuya = None
            log.warning("tinytuya недоступен: %s", exc)
        if self._tinytuya is not None:
            try:
                d = self._tinytuya.OutletDevice(rec.get("id", ""), rec.get("ip", ""), rec.get("key", ""))
                d.set_version(float(rec.get("version", 3.3)))
                d.set_socketTimeout(3)
                if rec.get("protocol_version"):
                    d.set_socketRetryLimit(1)
                if rec.get("bulb") is not None:
                    d.set_retry(True) if rec.get("bulb") else None
                self._dev = d
            except Exception as exc:
                log.warning("Tuya %s: ошибка устройства (%s)", rec.get("name"), exc)

    def get_state(self):
        if self._dev is None:
            return None
        try:
            data = self._dev.status()
            if isinstance(data, dict) and "Error" in data:
                log.warning("Tuya %s: %s", self.rec.get("name"), data.get("Error"))
                return None
            dps = data.get("dps", data) if isinstance(data, dict) else {}
            key = str(self.rec.get("switch_dp", "1"))
            val = dps.get(key)
            if val is None:
                for k, v in dps.items():
                    if isinstance(v, bool):
                        val = v
                        break
            return bool(val)
        except Exception as exc:
            log.warning("Tuya %s: нет связи (%s)", self.rec.get("name"), exc)
            return None

    def set_state(self, on):
        if self._dev is None:
            return None
        try:
            key = str(self.rec.get("switch_dp", "1"))
            res = self._dev.turn_on() if on else self._dev.turn_off()
            if isinstance(res, dict) and "Error" in res and key != "1":
                res = self._dev.set_value(key, bool(on))
            time.sleep(0.2)
            return self.get_state()
        except Exception as exc:
            log.warning("Tuya %s: ошибка управления (%s)", self.rec.get("name"), exc)
            return None


class Plugs:
    """Список умных розеток (virtual / tasmota / tuya), хранение в plugs.json, управление и опрос состояния."""

    def __init__(self, cfg, core=None, hub=None):
        pc = cfg.get("plugs", {})
        self.enabled = bool(pc.get("enabled", True))
        self.path = pc.get("store", "plugs.json")
        if not os.path.isabs(self.path):
            self.path = os.path.join(ROOT, self.path)
        self.poll_interval = float(pc.get("poll_interval_s", 15))
        self.state = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._load()

    def _load(self):
        if not os.path.exists(self.path):
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"plugs": []}, f, ensure_ascii=False, indent=2)
            self.data = {"plugs": []}
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                self.data = json.load(f)
            if not isinstance(self.data.get("plugs"), list):
                self.data["plugs"] = []
        except Exception as exc:
            log.warning("plugs.json повреждён (%s), создаю новый", exc)
            self.data = {"plugs": []}

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def _driver(self, rec):
        kind = (rec.get("type") or "virtual").lower()
        if kind == "tasmo":
            kind = "tasmota"
        if kind == "tasmota":
            return TasmotaDevice(rec)
        if kind == "tuya":
            return TuyaDevice(rec)
        return VirtualDevice(rec)

    def list(self):
        with self._lock:
            recs = [dict(r) for r in self.data["plugs"]]
        for rec in recs:
            rec["state"] = self.state.get(rec["id"], rec.get("state") if rec.get("type") == "virtual" else None)
        return recs

    def get(self, plug_id):
        with self._lock:
            for r in self.data["plugs"]:
                if r["id"] == plug_id:
                    rec = dict(r)
                    rec["state"] = self.state.get(plug_id, rec.get("state") if rec.get("type") == "virtual" else None)
                    return rec
        return None

    def add(self, rec):
        rec = dict(rec)
        rec["id"] = (rec.get("id") or ("plug%d" % int(time.time()))).strip()
        rec["name"] = (rec.get("name") or rec["id"]).strip()
        rec["type"] = (rec.get("type") or "virtual").lower()
        if rec["type"] == "tasmo":
            rec["type"] = "tasmota"
        if rec.get("aliases") and isinstance(rec["aliases"], str):
            rec["aliases"] = [a.strip() for a in rec["aliases"].split(",") if a.strip()]
        rec.setdefault("aliases", [])
        if rec["type"] == "virtual":
            rec.setdefault("state", False)
        with self._lock:
            for i, r in enumerate(self.data["plugs"]):
                if r["id"] == rec["id"]:
                    self.data["plugs"][i] = rec
                    self._save()
                    return rec
            self.data["plugs"].append(rec)
            self._save()
        self.refresh_one(rec["id"])
        return rec

    def remove(self, plug_id):
        with self._lock:
            before = len(self.data["plugs"])
            self.data["plugs"] = [r for r in self.data["plugs"] if r["id"] != plug_id]
            self._save()
            return len(self.data["plugs"]) < before

    def refresh_one(self, plug_id):
        rec = None
        with self._lock:
            for r in self.data["plugs"]:
                if r["id"] == plug_id:
                    rec = dict(r)
                    break
        if rec is None:
            return None
        st = self._driver(rec).get_state()
        if st is not None:
            self.state[plug_id] = st
            if rec["type"] == "virtual":
                with self._lock:
                    for r in self.data["plugs"]:
                        if r["id"] == plug_id:
                            r["state"] = st
                self._save()
        return self.state.get(plug_id)

    def refresh_all(self):
        for rec in self.list():
            self.refresh_one(rec["id"])
        return self.list()

    def set_state(self, plug_id, on):
        rec = None
        with self._lock:
            for r in self.data["plugs"]:
                if r["id"] == plug_id:
                    rec = dict(r)
                    break
        if rec is None:
            return None
        drv = self._driver(rec)
        if hasattr(drv, "set_state"):
            st = drv.set_state(bool(on))
        else:
            st = None
        if st is not None:
            self.state[plug_id] = st
            if rec["type"] == "virtual":
                with self._lock:
                    for r in self.data["plugs"]:
                        if r["id"] == plug_id:
                            r["state"] = st
                self._save()
        return self.state.get(plug_id)

    def find(self, text):
        norm = normalize_name(text)
        if not norm:
            return None
        with self._lock:
            recs = [dict(r) for r in self.data["plugs"]]
        best = None
        best_score = 0
        for rec in recs:
            names = [rec.get("name", "")] + list(rec.get("aliases", []))
            for nm in names:
                n = normalize_name(nm)
                if not n:
                    continue
                if n in norm:
                    score = 100 + len(n)
                else:
                    ws = [w for w in n.split() if len(w) > 2]
                    hit = sum(1 for w in ws if w in norm)
                    score = hit * 10 if hit > 0 else 0
                if score > best_score:
                    best_score = score
                    best = rec
        return best

    def handle_command(self, text):
        """Понимает: «включи/выключи <имя>», «состояние <имя>», «какие розетки включены». Возвращает (ответ, действия) или None."""
        t = " " + text.lower().replace("ё", "е") + " "
        t = " ".join(t.split())
        if "какие розетки" in t or "все розетки" in t or "список розеток" in t:
            plugs = self.list()
            if not plugs:
                return "Розетки не подключены.", []
            on = [p["name"] for p in plugs if p.get("state") is True]
            off = [p["name"] for p in plugs if p.get("state") is False]
            parts = []
            if on:
                parts.append("включены: " + ", ".join(on))
            if off:
                parts.append("выключены: " + ", ".join(off))
            unknown = [p["name"] for p in plugs if p.get("state") is None]
            if unknown:
                parts.append("нет связи: " + ", ".join(unknown))
            return "Розетки. " + ". ".join(parts) + ".", []

        on_hit = any(w in t for w in ON_WORDS)
        off_hit = any(w in t for w in OFF_WORDS)
        is_cmd = on_hit or off_hit or any(w in t for w in STATUS_WORDS)
        if not is_cmd:
            return None
        rec = self.find(t)
        if rec is None:
            return None
        name = rec["name"]
        if on_hit and not off_hit:
            st = self.set_state(rec["id"], True)
            if st is None:
                return "Не удалось включить: %s — нет связи." % name, [{"type": "plug", "id": rec["id"], "name": name, "state": None}]
            return "Включила: %s." % name, [{"type": "plug", "id": rec["id"], "name": name, "state": st}]
        if off_hit and not on_hit:
            st = self.set_state(rec["id"], False)
            if st is None:
                return "Не удалось выключить: %s — нет связи." % name, [{"type": "plug", "id": rec["id"], "name": name, "state": None}]
            return "Выключила: %s." % name, [{"type": "plug", "id": rec["id"], "name": name, "state": st}]
        st = self.refresh_one(rec["id"])
        if st is None:
            return "%s — нет связи." % name, []
        return ("%s сейчас %s." % (name, "включена" if st else "выключена")), [{"type": "plug", "id": rec["id"], "name": name, "state": st}]

    # ---- поиск розеток в локальной сети ----
    def _find_ssdp(self, timeout=3.0):
        """SSDP/UPnP: устройства отвечают на M-SEARCH (розетки Tuya/Smart Life и др.)."""
        found = []
        msg = ("M-SEARCH * HTTP/1.1\r\n"
               "HOST: 239.255.255.250:1900\r\n"
               "MAN: \"ssdp:discover\"\r\n"
               "MX: 2\r\n"
               "ST: ssdp:all\r\n\r\n").encode("ascii")
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.settimeout(0.5)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            s.sendto(msg, ("239.255.255.250", 1900))
            end = time.time() + timeout
            while time.time() < end:
                try:
                    data, addr = s.recvfrom(4096)
                except socket.timeout:
                    continue
                text = data.decode("utf-8", "ignore")
                st = re.search(r"(?im)^ST:\s*(.+)$", text)
                sv = re.search(r"(?im)^SERVER:\s*(.+)$", text)
                loc = re.search(r"(?im)^LOCATION:\s*(.+)$", text)
                label = (st.group(1).strip() if st else "SSDP")
                if not loc and not sv:
                    continue
                found.append({
                    "ip": addr[0],
                    "source": "SSDP",
                    "label": label,
                    "server": (sv.group(1).strip() if sv else ""),
                    "host": addr[0],
                })
            s.close()
        except Exception as exc:
            log.debug("SSDP: %s", exc)
        return found

    def _find_tasmota(self, subnet, timeout=0.6):
        """Tasmota: опрос порта 80 в подсети, признак — ответ /cm?cmnd=Power."""
        ips = ["%s.%d" % (subnet, i) for i in range(1, 255)]
        out = []

        def probe(ip):
            try:
                r = httpx.get("http://%s/cm?cmnd=Power" % ip, timeout=timeout)
                if r.status_code == 200 and ("POWER" in r.text.upper()):
                    try:
                        data = r.json()
                        device = str(data.get("DeviceName", "") or "")
                    except Exception:
                        device = ""
                    return {"ip": ip, "source": "Tasmota", "label": device or "Tasmota-розетка", "host": ip}
            except Exception:
                pass
            return None

        try:
            with ThreadPoolExecutor(max_workers=64) as ex:
                for res in ex.map(probe, ips):
                    if res:
                        out.append(res)
        except Exception as exc:
            log.debug("Скан Tasmota: %s", exc)
        return out

    def _find_mdns(self, timeout=2.0):
        """mDNS: слушаем порт 5353 на запросы устройств (Tasmota шлёт _tasmota._tcp)."""
        out = []
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton("224.0.0.251") + socket.inet_aton("0.0.0.0"))
            s.bind(("", 5353))
            s.settimeout(0.5)
            end = time.time() + timeout
            seen = set()
            while time.time() < end:
                try:
                    data, addr = s.recvfrom(4096)
                except socket.timeout:
                    continue
                low = data.lower()
                if b"tasmota" in low or b"tuya" in low or b"smart" in low:
                    if addr[0] in seen:
                        continue
                    seen.add(addr[0])
                    out.append({"ip": addr[0], "source": "mDNS", "label": "Tasmota/Tuya (mDNS)", "host": addr[0]})
            s.close()
        except Exception as exc:
            log.debug("mDNS: %s", exc)
        return out

    def _find_tuya(self, timeout=3.0):
        """Tuya/Smart Life: devices раздают UDP-вещание; tinytuya ловит их и сообщает IP и gwId."""
        out = []
        try:
            import tinytuya
            old = getattr(tinytuya, "SCANTIME", None)
            try:
                tinytuya.SCANTIME = float(timeout)
                devices = tinytuya.deviceScan(verbose=False, color=False, poll=False)
            finally:
                if old is not None:
                    tinytuya.SCANTIME = old
            if isinstance(devices, dict):
                for key, dev in devices.items():
                    if not isinstance(dev, dict):
                        continue
                    ip = dev.get("ip") or key
                    out.append({
                        "ip": ip,
                        "source": "Tuya",
                        "label": dev.get("name") or ("Tuya %s" % (dev.get("gwId") or dev.get("id") or "")),
                        "host": ip,
                        "device_id": dev.get("gwId") or dev.get("id") or "",
                        "version": str(dev.get("version") or ""),
                    })
        except Exception as exc:
            log.debug("Tinytuya скан: %s", exc)
        return out

    @staticmethod
    def _subnet():
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            if ip and not ip.startswith("127."):
                return ".".join(ip.split(".")[:3])
        except Exception:
            pass
        return None

    def find_in_network(self, scan=True, timeout=3.0):
        """Ищет розетки в локальной сети: SSDP + mDNS + (по желанию) скан порта 80 подсети."""
        now = time.time()
        found = []
        found.extend(self._find_ssdp(timeout))
        found.extend(self._find_mdns(min(2.0, timeout)))
        found.extend(self._find_tuya(min(3.0, timeout)))
        if scan:
            subnet = self._subnet()
            if subnet:
                found.extend(self._find_tasmota(subnet))
        # свести дубли по IP
        merged = {}
        for f in found:
            ip = f.get("ip")
            if not ip:
                continue
            if ip not in merged:
                merged[ip] = f
            else:
                srcs = set(merged[ip].get("sources") or [merged[ip].get("source")])
                srcs.add(f.get("source"))
                merged[ip]["sources"] = sorted(x for x in srcs if x)
                if f.get("source") == "Tasmota" and merged[ip].get("source") != "Tasmota":
                    merged[ip]["source"] = "Tasmota"
                    merged[ip]["label"] = f.get("label") or merged[ip].get("label")
        result = list(merged.values())
        self._last_scan = {"time": now, "found": result}
        log.info("Поиск розеток: найдено %d (%s)", len(result), ", ".join(sorted({r.get("source", "?") for r in result})) or "нет")
        return result

    def start_polling(self):
        if self._thread is not None or self.poll_interval <= 0:
            return

        def loop():
            while not self._stop.wait(self.poll_interval):
                try:
                    self.refresh_all()
                except Exception:
                    log.exception("Ошибка опроса розеток")

        self._thread = threading.Thread(target=loop, name="eva-plugs", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
