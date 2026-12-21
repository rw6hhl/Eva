import json
import logging
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import AUTHOR, FW_VERSION, __version__
from .actions_store import ACTION_TYPES
from .config import ROOT

log = logging.getLogger("eva.web")


class WebApp:
    def __init__(self, core, hub, cfg):
        self.core = core
        self.hub = hub
        self.cfg = cfg
        self.started_at = time.time()

    def ollama_status(self):
        try:
            ok, names = self.core.llm.check()
            return ok, names
        except Exception:
            return False, []

    def say(self, text):
        """Озвучивает фразу через активный голосовой режим: «Компьютер» (микрофон/динамик ПК) и/или плату ESP32."""
        said_pc = False
        pc = getattr(self.core, "pc_voice", None)
        if pc is not None and getattr(pc, "active", False):
            try:
                said_pc = bool(pc.say(text))
            except Exception:
                log.exception("Не удалось озвучить фразу на ПК")
        said_dev = False
        try:
            said_dev = bool(self.hub.broadcast_say(text))
        except Exception:
            log.exception("Не удалось озвучить фразу на плате")
        return (said_pc or said_dev), said_pc, said_dev

    def status(self):
        ok, names = self.ollama_status()
        cc = self.core.commands
        dev = self.hub.device_info()
        return {
            "ok": True,
            "version": __version__,
            "fw_version": dev.get("fw") or self.core.fw_version or FW_VERSION,
            "author": AUTHOR,
            "wake_word": self.core.wake_word,
            "ack_wake": self.core.ack_wake,
            "ack_command": self.core.ack_command,
            "voice_settings": self.core.voice_settings(),
            "model": self.core.llm.model,
            "vision_model": self.core.llm.vision_model,
            "ollama_ok": ok,
            "tts_voice": os.path.basename(getattr(self.core.tts, "model_path", "")),
            "tts_rate": self.core.tts.sample_rate,
            "out_rate": self.core.out_rate,
            "vision": self.core.vision.available(),
            "images": self.core.images.available(),
            "device": self.hub.device_connected(),
            "device_name": dev.get("name", ""),
            "device_ip": dev.get("ip", ""),
            "pan": cc.pan,
            "tilt": cc.tilt,
            "volume": self.core.gain_percent,
            "monitor": self.core.monitor.state(),
            "requests": self.core.monitor.snapshot()["entries"][:40],
            "plugs": self.core.plugs.list() if self.core.plugs.enabled else [],
            "qa": self.core.qa.list() if self.core.qa_enabled else [],
            "unknown": self.core.unknown.list() if getattr(self.core, "unknown_enabled", True) else [],
            "command_actions": self.core.command_actions.list(),
            "command_action_types": ACTION_TYPES,
            "answer_urls": {"urls": self.core.answer_urls.list(), "updated": getattr(self.core.answer_urls, "updated", ""), "max": 30},
            "people": self.core.people_snapshot(),
            "ui": getattr(self.core, "ui_target", None),
            "ui_click": getattr(self.core, "ui_click", None),
            "ui_voice": getattr(self.core, "ui_voice", None),
            "answer_media": self.core.image_info(),
            "voice_mode": self.core.voice_mode,
            "modes": self.core.modes_snapshot(),
            "voice_filter": self.core.voice_filter_state(),
            "phrases": self.core.phrases.phrase_snapshot(),
            "cough_train": self.core.cough_train.snapshot(),
            "voice_mode_available": bool(getattr(self.core, "pc_voice", None) is not None),
            "pc_voice": (self.core.pc_voice.status() if getattr(self.core, "pc_voice", None) is not None else {"active": False, "error": ""}),
        }


class _Handler(BaseHTTPRequestHandler):
    server_version = "EvaWeb/0.8"

    def log_message(self, fmt, *args):
        return

    def _send_json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_file(self, path, ctype):
        with open(path, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _path_query(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[-1] for k, v in urllib.parse.parse_qs(u.query).items()}
        return u.path, q

    def do_GET(self):
        path, q = self._path_query()
        app = self.server.app
        try:
            if path in ("/", "/index.html"):
                self._send_file(os.path.join(ROOT, "web", "index.html"), "text/html; charset=utf-8")
            elif path == "/api/status":
                self._send_json(200, app.status())
            elif path == "/api/servo":
                pan = max(0, min(180, int(q.get("pan", 90))))
                tilt = max(0, min(180, int(q.get("tilt", 90))))
                app.core.commands.pan = pan
                app.core.commands.tilt = tilt
                app.hub.broadcast_json({"type": "servo", "pan": pan, "tilt": tilt})
                self._send_json(200, {"ok": True, "pan": pan, "tilt": tilt, "device": app.hub.device_connected()})
            elif path == "/api/led":
                r = int(q.get("r", 0))
                g = int(q.get("g", 0))
                b = int(q.get("b", 0))
                blink = int(q.get("blink", 0))
                msg = {"type": "led", "r": r, "g": g, "b": b}
                if blink > 0:
                    msg["blink"] = blink
                app.hub.broadcast_json(msg)
                self._send_json(200, {"ok": True, "device": app.hub.device_connected()})
            elif path == "/api/volume":
                p = app.core.set_volume(int(q.get("percent", 200)))
                app.hub.broadcast_json({"type": "volume", "percent": p})
                self._send_json(200, {"ok": True, "percent": p, "device": app.hub.device_connected()})
            elif path == "/api/image":
                query = q.get("q", "").strip()
                res = app.core.show_image(query)
                image = res.get("image")
                if image:
                    app.hub.broadcast_image(image)
                self._send_json(200, {"reply": res.get("reply", ""), "sent": bool(image),
                                      "device": app.hub.device_connected()})
            elif path == "/api/plugs":
                self._send_json(200, {"ok": True, "plugs": app.core.plugs.list()})
            elif path == "/api/plugs/turn":
                pid = q.get("id", "")
                on = q.get("on", "0") in ("1", "true", "on")
                st = app.core.plugs.set_state(pid, on)
                self._send_json(200, {"ok": st is not None, "id": pid, "state": st})
            elif path == "/api/plugs/remove":
                pid = q.get("id", "")
                removed = app.core.plugs.remove(pid)
                self._send_json(200, {"ok": removed, "id": pid})
            elif path == "/api/plugs/refresh":
                self._send_json(200, {"ok": True, "plugs": app.core.plugs.refresh_all()})
            elif path == "/api/plugs/discover":
                found = app.core.plugs.find_in_network(scan=True, timeout=3.0)
                known = {(p.get("ip") or p.get("host") or "").strip() for p in app.core.plugs.list()}
                for f in found:
                    f["known"] = (f.get("ip") or "") in known
                self._send_json(200, {"ok": True, "found": found, "count": len(found)})
            elif path == "/api/monitor/clear":
                app.core.monitor.clear()
                self._send_json(200, {"ok": True})
            elif path == "/api/qa":
                self._send_json(200, {"ok": True, "items": app.core.qa.list()})
            elif path == "/api/answer_image.jpg":
                im = app.core.image_jpeg()
                want = q.get("id")
                if not im or not im.get("jpeg") or (want and str(im["id"]) != str(want)):
                    self._send_json(404, {"error": "нет картинки"})
                else:
                    jpeg = im["jpeg"]
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(jpeg)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(jpeg)
            elif path == "/api/uia/buttons":
                from . import uia
                res = uia.list_buttons(q.get("window") or "")
                if q.get("active"):
                    # кнопки именно активного окна (Win32): без подстановки первого попавшегося
                    try:
                        from . import pc_ctl
                        fg = pc_ctl.foreground_window()
                    except Exception:
                        fg = None
                    if not fg:
                        res = {"ok": False, "error": "активное окно не найдено", "buttons": [], "window": ""}
                    elif (res.get("window") or "").strip().lower() != (fg.get("title") or "").strip().lower():
                        res = {"ok": True, "window": "", "buttons": []}
                self._send_json(200, {"ok": bool(res.get("ok")), "window": res.get("window", ""),
                                      "buttons": res.get("buttons") or [], "error": res.get("error") or None})
            elif path == "/api/update/check":
                from .update import check_update
                res = check_update()
                self._send_json(200, res)
            elif path == "/api/camera.jpg":
                jpeg = app.core.vision.latest_jpeg()
                if jpeg is None:
                    jpeg, err = app.core.vision.snapshot_jpeg()
                if not jpeg:
                    self._send_json(503, {"error": "камера недоступна"})
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(jpeg)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(jpeg)
            else:
                self._send_json(404, {"error": "not found"})
        except Exception as exc:
            log.exception("Ошибка обработки GET %s", path)
            self._send_json(500, {"error": str(exc)})

    def do_POST(self):
        path, q = self._path_query()
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            body = {}
        app = self.server.app
        try:
            if path == "/api/text":
                text = (body.get("text") or "").strip()
                if not text:
                    self._send_json(400, {"error": "пустой текст"})
                    return
                res = app.core.process_text(text, wake_required=False, source="веб-панель")
                self._send_json(200, {"reply": res.get("reply", ""), "actions": res.get("actions", []),
                                      "links": res.get("links", [])})
            elif path == "/api/plugs/add":
                if not (body.get("name") or "").strip():
                    self._send_json(400, {"error": "укажите название розетки"})
                    return
                rec = app.core.plugs.add(body)
                self._send_json(200, {"ok": True, "plug": rec})
            elif path == "/api/monitor/clear":
                app.core.monitor.clear()
                self._send_json(200, {"ok": True})
            elif path == "/api/qa/add":
                item = app.core.qa.add(body.get("question"), body.get("answer"), body.get("aliases"))
                if item is None:
                    self._send_json(400, {"error": "нужны вопрос и ответ"})
                else:
                    self._send_json(200, {"ok": True, "item": item})
            elif path == "/api/qa/update":
                item = app.core.qa.update(body.get("id"), body.get("question"), body.get("answer"), body.get("aliases"))
                self._send_json(200, {"ok": item is not None, "item": item})
            elif path == "/api/qa/remove":
                ok = app.core.qa.remove(body.get("id"))
                self._send_json(200, {"ok": ok})
            elif path == "/api/answer_save":
                ok, msg = app.core.save_answer(body.get("question"), body.get("answer"))
                if not ok:
                    self._send_json(400, {"ok": False, "error": msg})
                else:
                    self._send_json(200, {"ok": True, "result": msg})
            elif path == "/api/unknown/remove":
                ok = app.core.unknown.remove(body.get("id"))
                self._send_json(200, {"ok": ok})
            elif path == "/api/unknown/clear":
                app.core.unknown.clear()
                self._send_json(200, {"ok": True})
            elif path == "/api/unknown/to_qa":
                it = app.core.unknown.get(body.get("id") or "")
                if not it:
                    self._send_json(404, {"error": "вопрос не найден"})
                    return
                question = (body.get("question") or it.get("question") or "").strip()
                ok, msg = app.core.save_answer(question, body.get("answer"))
                if ok:
                    app.core.unknown.remove(it["id"])
                self._send_json(200, {"ok": ok, "result": msg, "error": None if ok else msg})
            elif path == "/api/command_actions/add":
                act = body.get("action") if isinstance(body.get("action"), dict) else {}
                item, err = app.core.command_actions.add(
                    body.get("command"),
                    {"type": body.get("type") or act.get("type") or "",
                     "target": body.get("target") if body.get("target") is not None else (act.get("target") or ""),
                     "window": body.get("window") if body.get("window") is not None else (act.get("window") or "")},
                    body.get("id") or None,
                )
                self._send_json(200 if err is None else 400, {"ok": err is None, "item": item, "error": err,
                                                              "items": app.core.command_actions.list()})
            elif path == "/api/command_actions/remove":
                ok = app.core.command_actions.remove(body.get("id"))
                self._send_json(200, {"ok": ok, "items": app.core.command_actions.list()})
            elif path == "/api/command_actions/clear":
                app.core.command_actions.clear()
                self._send_json(200, {"ok": True, "items": []})
            elif path == "/api/answer_urls":
                if body.get("urls") is not None:
                    urls_in = body.get("urls") or []
                    if isinstance(urls_in, str):
                        urls_in = [urls_in]
                    text_in = ", ".join(str(x) for x in urls_in)
                else:
                    text_in = str(body.get("text") or "")
                ok, urls, errors = app.core.answer_urls.set_from_text(text_in)
                self._send_json(200, {"ok": ok, "urls": urls, "errors": errors})
            elif path == "/api/answer_urls/clear":
                app.core.answer_urls.clear()
                self._send_json(200, {"ok": True, "urls": []})
            elif path == "/api/answer_urls/check":
                results = []
                for u in app.core.answer_urls.list():
                    okc, res = app.core.answer_urls.check(u)
                    results.append({"url": u, "ok": okc, "title": res.get("title", ""), "chars": res.get("chars", 0),
                                    "error": res.get("error", ""), "status": res.get("status", 0)})
                self._send_json(200, {"ok": True, "results": results})
            elif path == "/api/voice_filter/threshold":
                if body.get("reset"):
                    v = app.core.voice_threshold_reset()
                else:
                    v = app.core.voice_threshold_set(body.get("threshold"))
                self._send_json(200, {"ok": v is not None, "threshold": app.core.people.threshold,
                                      "voice_filter": app.core.voice_filter_state()})
            elif path == "/api/people/enroll_voice":
                if not app.core.current_person_name():
                    self._send_json(200, {"ok": False, "reply": "Сначала выберите текущего человека в разделе «Люди»."})
                else:
                    reply = app.core.enroll_voice_start(90)
                    said, said_pc, said_dev = app.say(reply)
                    self._send_json(200, {"ok": True, "reply": reply, "said": said, "said_pc": said_pc})
            elif path == "/api/people/enroll":
                if body.get("stop"):
                    app.core.enroll_cancel()
                    said, said_pc, said_dev = app.say("Хорошо, знакомство отменила.")
                    self._send_json(200, {"ok": True, "stopped": True, "said": said,
                                          "said_pc": said_pc, "said_dev": said_dev})
                else:
                    greeting = app.core.enroll_start(60)
                    said, said_pc, said_dev = app.say(greeting)
                    self._send_json(200, {"ok": True, "greeting": greeting, "said": said,
                                          "said_pc": said_pc, "said_dev": said_dev})
            elif path == "/api/people/add":
                p, err = app.core.people.add(body.get("name"), body.get("aliases"))
                self._send_json(200, {"ok": err is None, "person": p, "error": err})
            elif path == "/api/people/current":
                ok = app.core.set_current_person(body.get("name"))
                self._send_json(200, {"ok": ok, "current": app.core._current,
                                      "error": None if ok else "имя не найдено в списке"})
            elif path == "/api/people/remove":
                ok = app.core.people_remove(body.get("id"))
                self._send_json(200, {"ok": ok})
            elif path == "/api/voice_mode":
                ok, err = app.core.set_voice_mode(body.get("mode"))
                said = False
                if ok:
                    if app.core.voice_mode == "pc":
                        pc = getattr(app.core, "pc_voice", None)
                        said = bool(pc is not None and pc.say("Включен режим запросов с компьютера."))
                    else:
                        said = app.hub.broadcast_say("Включен режим запросов с ESP32.")
                self._send_json(200, {"ok": ok, "voice_mode": app.core.voice_mode, "error": err, "announced": said,
                                      "pc_voice": (app.core.pc_voice.status() if getattr(app.core, "pc_voice", None) is not None else None)})
            elif path == "/api/modes":
                modes = app.core.set_modes(body)
                self._send_json(200, {"ok": True, "modes": modes})
            elif path == "/api/modes/phrases":
                data = app.core.set_modes({"phrases": body.get("phrases") or {}})
                self._send_json(200, {"ok": True, "modes": data, "phrases": app.core.phrases.phrase_snapshot()})
            elif path == "/api/modes/phrase_reset":
                key = str(body.get("key") or "").strip()
                cur = app.core.phrases.custom_snapshot()
                cur.pop(key, None)
                app.core.phrases.set_custom(cur)
                data = app.core.set_modes({"phrases": {}})
                self._send_json(200, {"ok": True, "modes": data, "phrases": app.core.phrases.phrase_snapshot()})
            elif path == "/api/update/apply":
                from .update import apply_update
                from .system import schedule_restart
                res = apply_update()
                if res.get("ok") and res.get("updated"):
                    res["restart"] = schedule_restart(1.5)
                self._send_json(200, res)
            elif path == "/api/modes/train":
                kind = str(body.get("kind") or "cough").strip().lower()
                seconds = body.get("seconds") or 4.0
                ok, msg = app.core.train_sound(kind, seconds)
                self._send_json(200, {"ok": ok, "message": msg, "error": None if ok else msg,
                                      "cough_train": app.core.cough_train.snapshot()})
            elif path == "/api/modes/train/clear":
                app.core.cough_train.clear()
                self._send_json(200, {"ok": True, "cough_train": app.core.cough_train.snapshot()})
            elif path == "/api/restart":
                from .system import schedule_restart
                ok = schedule_restart(1.0)
                self._send_json(200, {"ok": ok, "message": "Сервер перезагружается"})
            elif path == "/api/voice":
                ok = app.core.set_voice(body.get("gender") or body.get("voice") or "female", body.get("voice"))
                self._send_json(200, {"ok": ok, "voice_settings": app.core.voice_settings(),
                                      "error": None if ok else "переключение голоса доступно только на движке Silero"})
            elif path == "/api/wake":
                ok = app.core.set_wake_word(body.get("wake_word"))
                self._send_json(200, {"ok": ok, "wake_word": app.core.wake_word,
                                      "error": None if ok else "слово пробуждения пустое или длиннее 40 символов"})
            else:
                self._send_json(404, {"error": "not found"})
        except Exception as exc:
            log.exception("Ошибка обработки POST %s", path)
            self._send_json(500, {"error": str(exc)})


def start_web(core, hub, cfg):
    web = cfg.get("web", {})
    if not web.get("enabled", True):
        return None
    host = web.get("host", "127.0.0.1")
    port = int(web.get("port", 8003))
    try:
        httpd = ThreadingHTTPServer((host, port), _Handler)
    except OSError as exc:
        log.warning("Веб-панель не запущена (%s:%d): %s", host, port, exc)
        return None
    httpd.daemon_threads = True
    httpd.app = WebApp(core, hub, cfg)
    thread = threading.Thread(target=httpd.serve_forever, name="eva-web", daemon=True)
    thread.start()
    log.info("Веб-панель «Ева»: http://%s:%d/", host, port)
    return httpd
