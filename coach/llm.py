"""Клиент локальной LLM (Ollama / любой OpenAI-совместимый сервер).

Главное свойство: при любой проблеме возвращает None, а не выдумку.
"""
from __future__ import annotations

import json
import time

import requests

from . import config


class LLM:
    def __init__(
        self,
        provider: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
    ):
        self.provider = (provider or config.LLM_PROVIDER).lower()
        self.model = model or config.LLM_MODEL
        self.base_url = (base_url or config.LLM_BASE_URL).rstrip("/")
        self.timeout = timeout or config.LLM_TIMEOUT
        self.enabled = self.provider not in ("", "none", "off")
        self._last_error: str | None = None

    # ------------------------------------------------------------------
    @property
    def last_error(self) -> str | None:
        return self._last_error

    def available(self) -> bool:
        if not self.enabled:
            return False
        try:
            if self.provider == "ollama":
                r = requests.get(f"{self.base_url}/api/tags", timeout=3)
                if r.status_code != 200:
                    self._last_error = f"HTTP {r.status_code}"
                    return False
                names = [m.get("name", "") for m in r.json().get("models", [])]
                base = self.model.split(":")[0]
                if names and not any(n == self.model or n.startswith(base + ":") for n in names):
                    self._last_error = f"модель {self.model} не скачана (ollama pull {self.model})"
                    return False
                return True
            r = requests.get(f"{self.base_url}/v1/models", timeout=3)
            return r.status_code == 200
        except requests.RequestException as e:
            self._last_error = f"нет соединения: {e}"
            return False

    # ------------------------------------------------------------------
    def chat(self, system: str, user: str, max_tokens: int = 220) -> str | None:
        if not self.enabled:
            return None
        try:
            if self.provider == "ollama":
                text = self._ollama(system, user, max_tokens)
            else:
                text = self._openai(system, user, max_tokens)
        except requests.RequestException as e:
            self._last_error = str(e)
            return None
        if not text or not text.strip():
            return None
        text = text.strip()
        # модели любят markdown — в чате он выглядит мусором
        for mark in ("**", "__", "###", "##", "#"):
            text = text.replace(mark, "")
        return text.strip()

    def _ollama(self, system: str, user: str, max_tokens: int) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "think": False,  # отключаем рассуждения: без этого 4B «думает» 10+ секунд
            "chat_template_kwargs": {"enable_thinking": False},
            "keep_alive": config.LLM_KEEP_ALIVE,
            "options": {
                "temperature": config.LLM_TEMPERATURE,
                "num_ctx": config.LLM_NUM_CTX,
                "num_predict": max_tokens,
            },
        }
        r = requests.post(f"{self.base_url}/api/chat", json=payload, timeout=self.timeout)
        if r.status_code == 400 and "think" in r.text:
            payload.pop("think", None)
            r = requests.post(f"{self.base_url}/api/chat", json=payload, timeout=self.timeout)
        r.raise_for_status()
        return r.json().get("message", {}).get("content", "")

    def _openai(self, system: str, user: str, max_tokens: int) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": config.LLM_TEMPERATURE,
            "max_tokens": max_tokens,
        }
        headers = {"Content-Type": "application/json"}
        if config.LLM_API_KEY:
            headers["Authorization"] = f"Bearer {config.LLM_API_KEY}"
        url = self.base_url if self.base_url.endswith("/chat/completions") else f"{self.base_url}/v1/chat/completions"
        r = requests.post(url, json=payload, headers=headers, timeout=self.timeout)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


def timed(fn, *args, **kwargs) -> tuple[object, float]:
    t = time.perf_counter()
    out = fn(*args, **kwargs)
    return out, time.perf_counter() - t
