from __future__ import annotations

import asyncio
import http.client
import json
from dataclasses import dataclass

from ..base import (
    SynthesizedSpeech,
    TTSProvider,
    TTSProviderStatus,
    TTSSynthesisOptions,
    TTSSynthesisRequestContext,
    VoiceOption,
)
from .gpt_sovits import _ALLOWED_CONTENT_TYPES
from .loopback_transport import (
    PinnedHTTPConnection,
    PinnedHTTPSConnection,
    REDIRECT_STATUSES,
    ValidatedEndpoint,
    resolve_loopback_addresses,
    validate_loopback_endpoint,
)

_JSON_CONTENT_TYPES = {"application/json", "application/problem+json"}


@dataclass(frozen=True, slots=True)
class SoVITSFrontConfig:
    base_url: str = "http://127.0.0.1:5001"
    default_voice: str = ""
    text_language: str = "zh"
    timeout_seconds: float = 120.0
    max_profiles_bytes: int = 256 * 1024
    max_response_bytes: int = 32 * 1024 * 1024
    max_profiles: int = 256
    max_profile_name_chars: int = 128


class SoVITSFrontTTSProvider(TTSProvider):
    name = "sovits-front"
    label = "SoVITS Front"

    def __init__(self, config: SoVITSFrontConfig) -> None:
        if config.timeout_seconds <= 0:
            raise ValueError("SoVITS Front timeout must be positive")
        if config.max_profiles_bytes <= 0 or config.max_response_bytes <= 0:
            raise ValueError("SoVITS Front response size limits must be positive")
        if config.max_profiles <= 0 or config.max_profile_name_chars <= 0:
            raise ValueError("SoVITS Front profile limits must be positive")
        base = validate_loopback_endpoint(config.base_url, provider_label="SoVITS Front")
        if base.path not in {"", "/"}:
            raise ValueError("SoVITS Front base URL must not contain a path or query")
        self._config = config
        self._profiles_endpoint = _with_path(base, "/api/profiles")
        self._tts_endpoint = _with_path(base, "/api/tts")

    @property
    def default_voice(self) -> str:
        return self._config.default_voice

    def status(self) -> TTSProviderStatus:
        return TTSProviderStatus(
            name=self.name,
            label=self.label,
            available=True,
            detail="SoVITS Front local adapter is configured.",
        )

    async def list_voices(self) -> list[VoiceOption]:
        names = await asyncio.to_thread(self._list_profile_names_sync)
        return [VoiceOption(name=name, short_name=name, display_name=name) for name in names]

    async def synthesize(
        self,
        *,
        text: str,
        options: TTSSynthesisOptions | None = None,
    ) -> SynthesizedSpeech:
        return await self.synthesize_with_context(text=text, options=options)

    async def synthesize_with_context(
        self,
        *,
        text: str,
        options: TTSSynthesisOptions | None = None,
        request_context: TTSSynthesisRequestContext | None = None,
    ) -> SynthesizedSpeech:
        selected_voice = ((options.voice if options else None) or self.default_voice).strip()
        names = await asyncio.to_thread(self._list_profile_names_sync)
        if not selected_voice or selected_voice not in names:
            raise ValueError("Unknown SoVITS Front profile")
        request_id = ""
        if request_context is not None:
            request_id = f"{request_context.turn_id}:{request_context.segment_sequence}"
        payload = {
            "profile_name": selected_voice,
            "text": text,
            "text_lang": self._config.text_language,
        }
        audio_bytes, content_type = await asyncio.to_thread(
            self._request_audio_sync, payload, request_id
        )
        return SynthesizedSpeech(
            audio_bytes=audio_bytes,
            content_type=content_type,
            file_extension=_ALLOWED_CONTENT_TYPES[content_type],
            provider=self.name,
            voice=selected_voice,
        )

    def _list_profile_names_sync(self) -> tuple[str, ...]:
        response, connection = self._request(self._profiles_endpoint, "GET")
        try:
            self._check_status(response, "profile")
            content_type = _content_type(response)
            if content_type not in _JSON_CONTENT_TYPES:
                raise RuntimeError("SoVITS Front returned unsupported profile content type")
            body = _read_limited(
                response,
                self._config.max_profiles_bytes,
                "SoVITS Front profile response exceeded size limit",
            )
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise RuntimeError("SoVITS Front returned invalid profile response") from None
            if not isinstance(payload, list) or len(payload) > self._config.max_profiles:
                raise RuntimeError("SoVITS Front returned invalid profile response")
            names: list[str] = []
            seen: set[str] = set()
            for item in payload:
                if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                    raise RuntimeError("SoVITS Front returned invalid profile response")
                name = item["name"].strip()
                if not name or len(name) > self._config.max_profile_name_chars or name in seen:
                    raise RuntimeError("SoVITS Front returned invalid profile response")
                seen.add(name)
                names.append(name)
            return tuple(names)
        finally:
            response.close()
            connection.close()

    def _request_audio_sync(
        self, payload: dict[str, object], request_id: str
    ) -> tuple[bytes, str]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "audio/wav",
            "Content-Length": str(len(body)),
        }
        if request_id:
            headers["X-Request-ID"] = request_id
        response, connection = self._request(
            self._tts_endpoint,
            "POST",
            body=body,
            headers=headers,
        )
        try:
            self._check_status(response, "request")
            content_type = _content_type(response)
            if content_type not in _ALLOWED_CONTENT_TYPES:
                raise RuntimeError("SoVITS Front returned unsupported audio content type")
            audio = _read_limited(
                response,
                self._config.max_response_bytes,
                "SoVITS Front response exceeded size limit",
            )
            if not audio:
                raise RuntimeError("SoVITS Front returned empty audio")
            return audio, content_type
        finally:
            response.close()
            connection.close()

    def _request(
        self,
        endpoint: ValidatedEndpoint,
        method: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[http.client.HTTPResponse, http.client.HTTPConnection]:
        addresses = resolve_loopback_addresses(
            endpoint.hostname,
            endpoint.port,
            provider_label="SoVITS Front",
        )
        connection: http.client.HTTPConnection
        connection_type = PinnedHTTPSConnection if endpoint.scheme == "https" else PinnedHTTPConnection
        connection = connection_type(
            endpoint.hostname,
            addresses[0],
            endpoint.port,
            timeout=self._config.timeout_seconds,
        )
        try:
            connection.request(method, endpoint.path, body=body, headers=headers or {"Accept": "application/json"})
            response = connection.getresponse()
            return response, connection
        except (OSError, http.client.HTTPException):
            connection.close()
            raise RuntimeError("SoVITS Front local service request failed") from None

    @staticmethod
    def _check_status(response: http.client.HTTPResponse, operation: str) -> None:
        if response.status in REDIRECT_STATUSES:
            raise RuntimeError("SoVITS Front redirect was rejected")
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"SoVITS Front {operation} failed with HTTP {response.status}")


def _with_path(endpoint: ValidatedEndpoint, path: str) -> ValidatedEndpoint:
    return ValidatedEndpoint(endpoint.scheme, endpoint.hostname, endpoint.port, path)


def _content_type(response: http.client.HTTPResponse) -> str:
    return response.getheader("content-type", "").split(";", 1)[0].strip().lower()


def _read_limited(response: http.client.HTTPResponse, limit: int, error: str) -> bytes:
    content_length = response.getheader("content-length")
    if content_length:
        try:
            if int(content_length) > limit:
                raise RuntimeError(error)
        except ValueError:
            raise RuntimeError("SoVITS Front returned invalid response metadata") from None
    body = response.read(limit + 1)
    if len(body) > limit:
        raise RuntimeError(error)
    return body
