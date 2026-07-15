from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from urllib.parse import urlparse

from ....providers.openai_compatible import OpenAICompatibleSettings


class WebLLMSettingsService:
    def __init__(self, workspace: Path) -> None:
        self._env_path = workspace / ".env"
        self._write_lock = threading.Lock()

    async def save(
        self,
        *,
        base_url: str,
        model: str,
        api_key_action: str,
        api_key: str | None,
    ) -> None:
        await asyncio.to_thread(
            self._save_sync,
            base_url=base_url,
            model=model,
            api_key_action=api_key_action,
            api_key=api_key,
        )

    @staticmethod
    def validate(*, base_url: str, model: str) -> tuple[str, str]:
        normalized_url = base_url.strip().rstrip("/")
        parsed = urlparse(normalized_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Base URL must be a valid http:// or https:// URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("Base URL must not contain credentials")

        normalized_model = model.strip()
        if not normalized_model:
            raise ValueError("Model name is required")
        return normalized_url, normalized_model

    def _save_sync(
        self,
        *,
        base_url: str,
        model: str,
        api_key_action: str,
        api_key: str | None,
    ) -> None:
        with self._write_lock:
            self._write_env_sync(
                base_url=base_url,
                model=model,
                api_key_action=api_key_action,
                api_key=api_key,
            )

    def _write_env_sync(
        self,
        *,
        base_url: str,
        model: str,
        api_key_action: str,
        api_key: str | None,
    ) -> None:
        updates = {
            "LLM_BASE_URL": base_url,
            "LLM_MODEL": model,
        }
        if api_key_action == "replace":
            updates["LLM_API_KEY"] = api_key or ""
        elif api_key_action == "delete":
            updates["LLM_API_KEY"] = "your-api-key"

        lines = self._env_path.read_text(encoding="utf-8").splitlines() if self._env_path.exists() else []
        updated_keys: set[str] = set()
        output: list[str] = []
        for line in lines:
            key = line.split("=", 1)[0].strip() if "=" in line else ""
            if key in updates:
                output.append(f"{key}={updates[key]}")
                updated_keys.add(key)
            else:
                output.append(line)

        for key, value in updates.items():
            if key not in updated_keys:
                output.append(f"{key}={value}")

        temporary_path = self._env_path.with_suffix(".env.tmp")
        temporary_path.write_text("\n".join(output) + "\n", encoding="utf-8")
        temporary_path.replace(self._env_path)


def public_llm_config(settings: OpenAICompatibleSettings) -> dict[str, object]:
    api_key = settings.api_key.strip()
    return {
        "base_url": settings.base_url,
        "model": settings.model,
        "api_key_configured": bool(api_key and api_key != "your-api-key"),
        "sends_text_to_remote_provider": True,
        "stores_api_key_in_plaintext_env": True,
    }
