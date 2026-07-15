from __future__ import annotations

import asyncio
import http.client
import ipaddress
import json
import socket
import ssl
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ..base import (
    SynthesizedSpeech,
    TTSProvider,
    TTSProviderStatus,
    TTSSynthesisOptions,
    TTSSynthesisRequestContext,
    VoiceOption,
)

_ALLOWED_CONTENT_TYPES = {
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/ogg": "ogg",
    "audio/flac": "flac",
}
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


@dataclass(frozen=True, slots=True)
class GPTSoVITSProfile:
    profile_id: str
    display_name: str
    endpoint: str
    reference_audio_path: str
    reference_text: str
    text_language: str = "zh"
    prompt_language: str = "zh"
    text_split_method: str = "cut5"
    batch_size: int = 1
    media_type: str = "wav"


@dataclass(frozen=True, slots=True)
class GPTSoVITSConfig:
    profiles: dict[str, GPTSoVITSProfile] = field(default_factory=dict)
    default_profile_id: str = ""
    timeout_seconds: float = 60.0
    max_response_bytes: int = 32 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class _ValidatedEndpoint:
    scheme: str
    hostname: str
    port: int
    path: str


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, hostname: str, address: str, port: int, *, timeout: float) -> None:
        super().__init__(hostname, port, timeout=timeout)
        self._address = address

    def connect(self) -> None:
        self.sock = socket.create_connection(
            (self._address, self.port),
            self.timeout,
            self.source_address,
        )


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, hostname: str, address: str, port: int, *, timeout: float) -> None:
        super().__init__(
            hostname,
            port,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
        self._address = address

    def connect(self) -> None:
        self.sock = socket.create_connection(
            (self._address, self.port),
            self.timeout,
            self.source_address,
        )
        if self._tunnel_host:
            self._tunnel()
        self.sock = self._context.wrap_socket(
            self.sock,
            server_hostname=self.host,
        )


class GPTSoVITSTTSProvider(TTSProvider):
    name = "gpt-sovits"
    label = "GPT-SoVITS"

    def __init__(self, config: GPTSoVITSConfig) -> None:
        if not config.profiles:
            raise ValueError("At least one GPT-SoVITS profile is required")
        if config.default_profile_id not in config.profiles:
            raise ValueError("GPT-SoVITS default profile is not configured")
        if config.max_response_bytes <= 0:
            raise ValueError("GPT-SoVITS response size limit must be positive")
        self._config = config
        self._endpoints = {
            profile_id: _validate_loopback_endpoint(profile.endpoint)
            for profile_id, profile in config.profiles.items()
        }

    @property
    def default_voice(self) -> str:
        return self._config.default_profile_id

    def status(self) -> TTSProviderStatus:
        return TTSProviderStatus(
            name=self.name,
            label=self.label,
            available=True,
            detail="GPT-SoVITS local profiles are configured.",
        )

    async def list_voices(self) -> list[VoiceOption]:
        return [
            VoiceOption(
                name=profile.profile_id,
                short_name=profile.profile_id,
                display_name=profile.display_name,
            )
            for profile in self._config.profiles.values()
        ]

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
        selected_profile_id = ((options.voice if options else None) or self.default_voice).strip()
        try:
            profile = self._config.profiles[selected_profile_id]
            endpoint = self._endpoints[selected_profile_id]
        except KeyError as exc:
            raise ValueError("Unknown GPT-SoVITS profile") from exc
        payload = {
            "text": text,
            "text_lang": profile.text_language,
            "ref_audio_path": profile.reference_audio_path,
            "prompt_lang": profile.prompt_language,
            "prompt_text": profile.reference_text,
            "text_split_method": profile.text_split_method,
            "batch_size": profile.batch_size,
            "media_type": profile.media_type,
            "streaming_mode": False,
        }
        request_id = ""
        if request_context is not None:
            request_id = f"{request_context.turn_id}:{request_context.segment_sequence}"
        audio_bytes, content_type = await asyncio.to_thread(
            self._request_sync,
            endpoint,
            payload,
            request_id,
        )
        return SynthesizedSpeech(
            audio_bytes=audio_bytes,
            content_type=content_type,
            file_extension=_ALLOWED_CONTENT_TYPES[content_type],
            provider=self.name,
            voice=selected_profile_id,
        )

    def _request_sync(
        self,
        endpoint: _ValidatedEndpoint,
        payload: dict[str, object],
        request_id: str,
    ) -> tuple[bytes, str]:
        addresses = _resolve_loopback_addresses(endpoint.hostname, endpoint.port)
        address = addresses[0]
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "audio/*",
            "Content-Length": str(len(body)),
        }
        if request_id:
            headers["X-Request-ID"] = request_id
        connection: http.client.HTTPConnection
        if endpoint.scheme == "https":
            connection = _PinnedHTTPSConnection(
                endpoint.hostname,
                address,
                endpoint.port,
                timeout=self._config.timeout_seconds,
            )
        else:
            connection = _PinnedHTTPConnection(
                endpoint.hostname,
                address,
                endpoint.port,
                timeout=self._config.timeout_seconds,
            )
        try:
            connection.request("POST", endpoint.path, body=body, headers=headers)
            response = connection.getresponse()
            if response.status in _REDIRECT_STATUSES:
                raise RuntimeError("GPT-SoVITS redirect was rejected")
            if response.status < 200 or response.status >= 300:
                raise RuntimeError(f"GPT-SoVITS request failed with HTTP {response.status}")
            content_type = response.getheader("content-type", "").split(";", 1)[0].strip().lower()
            if content_type not in _ALLOWED_CONTENT_TYPES:
                raise RuntimeError("GPT-SoVITS returned unsupported audio content type")
            content_length = response.getheader("content-length")
            if content_length:
                try:
                    if int(content_length) > self._config.max_response_bytes:
                        raise RuntimeError("GPT-SoVITS response exceeded size limit")
                except ValueError:
                    raise RuntimeError("GPT-SoVITS returned invalid response metadata") from None
            audio_bytes = response.read(self._config.max_response_bytes + 1)
            if len(audio_bytes) > self._config.max_response_bytes:
                raise RuntimeError("GPT-SoVITS response exceeded size limit")
            if not audio_bytes:
                raise RuntimeError("GPT-SoVITS returned empty audio")
            return audio_bytes, content_type
        except RuntimeError:
            raise
        except (OSError, http.client.HTTPException):
            raise RuntimeError("GPT-SoVITS local service request failed") from None
        finally:
            connection.close()


def _validate_loopback_endpoint(url: str) -> _ValidatedEndpoint:
    normalized = url.strip()
    parsed = urlsplit(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("GPT-SoVITS endpoint must be an HTTP(S) loopback URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("GPT-SoVITS endpoint must not contain credentials")
    if parsed.fragment:
        raise ValueError("GPT-SoVITS endpoint must not contain a fragment")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        raise ValueError("GPT-SoVITS endpoint has an invalid port") from None
    _resolve_loopback_addresses(parsed.hostname, port)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return _ValidatedEndpoint(parsed.scheme, parsed.hostname, port, path)


def _resolve_loopback_addresses(hostname: str, port: int) -> tuple[str, ...]:
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise ValueError("GPT-SoVITS endpoint could not be resolved") from None
    addresses = tuple(dict.fromkeys(info[4][0] for info in infos))
    if not addresses or any(not ipaddress.ip_address(address).is_loopback for address in addresses):
        raise ValueError("GPT-SoVITS endpoint must resolve only to loopback addresses")
    return addresses
