import logging
import threading
import time

log = logging.getLogger("eva.vision")


class Vision:
    """USB-веб-камера через OpenCV: снимок для зрения и поток кадров для веб-панели.

    Камера открывается один раз под общим замком и держится открытой в фоновом потоке.
    Оба потребителя (снимок для распознавания и JPEG для панели) читают с одной камеры,
    чтобы не было конфликта захвата устройства.
    """

    def __init__(self, cfg):
        v = cfg.get("vision", {})
        self.enabled = bool(v.get("enabled", True))
        self.device = int(v.get("camera_index", 0))
        self.width = int(v.get("width", 640))
        self.height = int(v.get("height", 480))
        self.warmup_frames = int(v.get("warmup_frames", 5))
        self.jpeg_quality = int(v.get("jpeg_quality", 80))
        self.preview_fps = float(v.get("preview_fps", 2.0))
        self._cap_lock = threading.Lock()
        self._frame_lock = threading.Lock()
        self._cap = None
        self._jpeg = None
        self._jpeg_time = 0.0
        self._stop = threading.Event()
        self._thread = None
        try:
            import cv2
            self.cv2 = cv2
        except Exception as exc:
            self.cv2 = None
            log.warning("OpenCV недоступен: %s", exc)

    def available(self):
        return self.enabled and self.cv2 is not None

    def _open_locked(self):
        cv2 = self.cv2
        cap = cv2.VideoCapture(self.device, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap.release()
            return None
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        for _ in range(max(1, self.warmup_frames)):
            cap.read()
        self._cap = cap
        log.info("Камера открыта: %dx%d", self.width, self.height)
        return cap

    def _release_locked(self):
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None

    def _grab_jpeg_locked(self):
        """Читает кадр с открытой камеры (при необходимости открывает её) и кодирует в JPEG."""
        cv2 = self.cv2
        cap = self._cap or self._open_locked()
        if cap is None:
            return None, "USB-камера не найдена"
        frame = None
        for _ in range(3):
            ok, f = cap.read()
            if ok and f is not None:
                frame = f
                break
        if frame is None:
            self._release_locked()
            return None, "камера не отдала кадр"
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), self.jpeg_quality])
        if not ok:
            return None, "не удалось закодировать кадр в JPEG"
        return buf.tobytes(), None

    def snapshot_jpeg(self):
        """Возвращает (jpeg_bytes, None) или (None, текст_ошибки)."""
        if not self.available():
            return None, "модуль OpenCV не установлен"
        with self._frame_lock:
            fresh = self._jpeg is not None and (time.time() - self._jpeg_time) < 1.0
            cached = self._jpeg
        if fresh:
            return cached, None
        with self._cap_lock:
            return self._grab_jpeg_locked()

    def start_preview(self):
        if not self.available() or self._thread is not None:
            return

        def loop():
            period = 1.0 / max(0.5, self.preview_fps)
            while not self._stop.is_set():
                t0 = time.time()
                try:
                    with self._cap_lock:
                        jpeg, err = self._grab_jpeg_locked()
                    if jpeg:
                        with self._frame_lock:
                            self._jpeg = jpeg
                            self._jpeg_time = time.time()
                    else:
                        time.sleep(1.0)
                        continue
                except Exception as exc:
                    log.warning("Ошибка камеры: %s", exc)
                    with self._cap_lock:
                        self._release_locked()
                    time.sleep(1.0)
                time.sleep(max(0.0, period - (time.time() - t0)))

        self._thread = threading.Thread(target=loop, name="eva-camera", daemon=True)
        self._thread.start()
        log.info("Поток камеры для панели запущен (%.1f кадров/с)", self.preview_fps)

    def stop_preview(self):
        self._stop.set()
        with self._cap_lock:
            self._release_locked()

    def latest_jpeg(self):
        with self._frame_lock:
            if self._jpeg is None or (time.time() - self._jpeg_time) > 3.0:
                return None
            return self._jpeg