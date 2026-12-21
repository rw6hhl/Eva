import base64
import re

import httpx


class Llm:
    """Диалог с локальной моделью через Ollama HTTP API, с памятью разговора и поддержкой картинок."""

    def __init__(self, cfg):
        oc = cfg["ollama"]
        self.url = oc["url"].rstrip("/")
        self.model = oc["model"]
        self.vision_model = (oc.get("vision_model") or "").strip()
        self.timeout = float(oc.get("timeout_s", 240))
        self.keep_alive = oc.get("keep_alive", "30m")
        self.options = {
            "num_predict": int(oc.get("num_predict", 160)),
            "temperature": float(oc.get("temperature", 0.6)),
        }
        self.system = cfg["system_prompt"]
        self.max_history = int(oc.get("history_messages", 0))
        if self.max_history <= 0:
            self.max_history = int(oc.get("context_messages", 4))
        self.history = []

    def clear_history(self):
        """Забыть контекст диалога (реплики последних вопросов и ответов)."""
        self.history = []

    def warmup(self):
        """Разминочный запрос: поднимает модель в память и кэш системного промпта до первого вопроса."""
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": self.system}, {"role": "user", "content": "Привет"}],
            "stream": False,
            "options": {"num_predict": 2, "temperature": 0.0},
            "keep_alive": self.keep_alive,
        }
        r = httpx.post(self.url + "/api/chat", json=payload, timeout=self.timeout)
        r.raise_for_status()
        return True

    def check(self):
        r = httpx.get(self.url + "/api/tags", timeout=10.0)
        r.raise_for_status()
        names = [m.get("name", "") for m in r.json().get("models", [])]
        found = any(n == self.model or n.startswith(self.model + ":") for n in names)
        return found, names

    def chat(self, text, image_jpeg=None):
        use_model = self.model
        user_msg = {"role": "user", "content": text}
        if image_jpeg:
            use_model = self.vision_model or self.model
            user_msg["images"] = [base64.b64encode(image_jpeg).decode("ascii")]
        hist = self.history[-self.max_history:] if self.max_history > 0 else []
        messages = [{"role": "system", "content": self.system}] + hist + [user_msg]
        payload = {
            "model": use_model,
            "messages": messages,
            "stream": False,
            "options": self.options,
            "keep_alive": self.keep_alive,
        }
        r = httpx.post(self.url + "/api/chat", json=payload, timeout=self.timeout)
        r.raise_for_status()
        answer = ((r.json().get("message") or {}).get("content") or "").strip()
        answer = re.sub(r"^\s*[-*#]+\s*", "", answer, flags=re.M).strip()
        if not answer:
            answer = "\u0418\u0437\u0432\u0438\u043d\u0438\u0442\u0435, \u043d\u0435 \u043f\u043e\u043b\u0443\u0447\u0438\u043b\u043e\u0441\u044c \u0441\u0444\u043e\u0440\u043c\u0443\u043b\u0438\u0440\u043e\u0432\u0430\u0442\u044c \u043e\u0442\u0432\u0435\u0442."
        if self.max_history > 0:
            self.history.append({"role": "user", "content": text})
            self.history.append({"role": "assistant", "content": answer})
            self.history = self.history[-self.max_history:]
        else:
            self.history = []
        return answer

    def describe_image(self, instruction_en, image_jpeg, max_tokens=96):
        """Короткое описание сцены vision-моделью по-английски (без истории диалога)."""
        payload = {
            "model": self.vision_model or self.model,
            "messages": [
                {"role": "system", "content": "You are a vision assistant. Describe the image in English, briefly, listing the main objects you actually see."},
                {"role": "user", "content": instruction_en, "images": [base64.b64encode(image_jpeg).decode("ascii")]},
            ],
            "stream": False,
            "options": {"num_predict": max_tokens, "temperature": 0.2},
            "keep_alive": self.keep_alive,
        }
        r = httpx.post(self.url + "/api/chat", json=payload, timeout=self.timeout)
        r.raise_for_status()
        return (((r.json().get("message") or {}).get("content")) or "").strip()

    def look(self, question_ru, image_jpeg):
        """Анализ снимка камеры: вопрос пользователя → vision-модель → краткий ответ по-русски.

        Для moondream (слабо знает русский) используется прежняя двухшаговая схема:
        английское описание сцены → ответ текстовой моделью.
        """
        model = (self.vision_model or self.model or "").strip()
        if not model:
            return self.chat(question_ru, image_jpeg=image_jpeg)
        if "moondream" in model.lower():
            desc = self.describe_image("List the main objects visible in the photo, with their colors and positions, in two short sentences.", image_jpeg, max_tokens=128)
            if desc:
                return self.answer_about_image(question_ru, desc)
            return self.chat(question_ru, image_jpeg=image_jpeg)
        system = ("Ты — Ева, домашний голосовой помощник. Посмотри на фотографию с камеры и ответь на вопрос "
                  "пользователя по-русски кратко, одним-двумя короткими предложениями, без списков, markdown и эмодзи. "
                  "Перечисляй основные объекты, которые реально видно на снимке; если на фото нет того, о чём "
                  "спрашивают, честно скажи, что этого не видно, и не придумывай.")
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": question_ru, "images": [base64.b64encode(image_jpeg).decode("ascii")]},
            ],
            "stream": False,
            "options": {"num_predict": 160, "temperature": 0.1},
            "keep_alive": self.keep_alive,
        }
        r = httpx.post(self.url + "/api/chat", json=payload, timeout=self.timeout)
        r.raise_for_status()
        answer = (((r.json().get("message") or {}).get("content")) or "").strip()
        answer = re.sub(r"^\s*[-*#]+\s*", "", answer, flags=re.M).strip()
        if not answer:
            answer = "Не получилось рассмотреть, что на снимке."
        return answer

    def answer_about_image(self, question_ru, description_en):
        """Ответ пользователю по-русски на основе английского описания сцены."""
        prompt = ("Пользователь спрашивает: «%s». Камера видит (описание на английском): %s. "
                  "Ответь пользователю по-русски кратко, одним-двумя предложениями, без markdown и эмодзи." % (question_ru, description_en))
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self.system},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "options": self.options,
            "keep_alive": self.keep_alive,
        }
        r = httpx.post(self.url + "/api/chat", json=payload, timeout=self.timeout)
        r.raise_for_status()
        answer = (((r.json().get("message") or {}).get("content")) or "").strip()
        answer = re.sub(r"^\s*[-*#]+\s*", "", answer, flags=re.M).strip()
        if not answer:
            answer = description_en
        if self.max_history > 0:
            self.history.append({"role": "user", "content": question_ru})
            self.history.append({"role": "assistant", "content": answer})
            self.history = self.history[-self.max_history:]
        else:
            self.history = []
        return answer

    def reset(self):
        self.history = []
