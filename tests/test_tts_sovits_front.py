from __future__ import annotations

import json
import os
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from echobot.tts import TTSSynthesisOptions
from echobot.tts.providers.sovits_front import SoVITSFrontConfig, SoVITSFrontTTSProvider


class _Handler(BaseHTTPRequestHandler):
    profiles = [
        {
            "name": "罐老师",
            "gpt_model": "private-model-canary",
            "sovits_model": "private-sovits-canary",
            "ref_audio": "private-path-canary",
            "prompt_text": "private-prompt-canary",
            "prompt_lang": "zh",
        }
    ]
    profiles_status = 200
    profiles_type = "application/json"
    profiles_raw: bytes | None = None
    tts_status = 200
    tts_type = "audio/wav"
    tts_body = b"RIFF-fixture-wave"
    redirect_location = ""
    request_payload: dict[str, object] | None = None

    def log_message(self, _format: str, *_args: object) -> None:
        return None

    def do_GET(self) -> None:
        if self.path != "/api/profiles":
            self.send_error(404)
            return
        body = self.profiles_raw
        if body is None:
            body = json.dumps(self.profiles, ensure_ascii=False).encode("utf-8")
        self.send_response(self.profiles_status)
        self.send_header("Content-Type", self.profiles_type)
        self.send_header("Content-Length", str(len(body)))
        if self.redirect_location:
            self.send_header("Location", self.redirect_location)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        if self.path != "/api/tts":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        self.__class__.request_payload = json.loads(self.rfile.read(length))
        self.send_response(self.tts_status)
        self.send_header("Content-Type", self.tts_type)
        self.send_header("Content-Length", str(len(self.tts_body)))
        if self.redirect_location:
            self.send_header("Location", self.redirect_location)
        self.end_headers()
        self.wfile.write(self.tts_body)


class _Server:
    def __enter__(self) -> "_Server":
        _Handler.profiles_status = 200
        _Handler.profiles_type = "application/json"
        _Handler.profiles_raw = None
        _Handler.tts_status = 200
        _Handler.tts_type = "audio/wav"
        _Handler.tts_body = b"RIFF-fixture-wave"
        _Handler.redirect_location = ""
        _Handler.request_payload = None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        return self

    def __exit__(self, *_args: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class SoVITSFrontProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_lists_only_safe_profile_names_and_synthesizes_selected_profile(self) -> None:
        with _Server() as fixture:
            provider = SoVITSFrontTTSProvider(
                SoVITSFrontConfig(base_url=fixture.base_url, default_voice="罐老师")
            )
            voices = await provider.list_voices()
            serialized = repr(voices)
            speech = await provider.synthesize(
                text="你好。", options=TTSSynthesisOptions(voice="罐老师")
            )

        self.assertEqual(["罐老师"], [voice.short_name for voice in voices])
        self.assertEqual("罐老师", voices[0].display_name)
        self.assertNotIn("private-model-canary", serialized)
        self.assertNotIn("private-path-canary", serialized)
        self.assertNotIn("private-prompt-canary", serialized)
        self.assertEqual(
            {"profile_name": "罐老师", "text": "你好。", "text_lang": "zh"},
            _Handler.request_payload,
        )
        self.assertEqual(b"RIFF-fixture-wave", speech.audio_bytes)
        self.assertEqual("sovits-front", speech.provider)

    async def test_rejects_unknown_voice_and_malformed_or_unsafe_profile_lists(self) -> None:
        with _Server() as fixture:
            provider = SoVITSFrontTTSProvider(SoVITSFrontConfig(base_url=fixture.base_url))
            with self.assertRaisesRegex(ValueError, "Unknown SoVITS Front profile"):
                await provider.synthesize(text="hello", options=TTSSynthesisOptions(voice="missing"))

            for raw in (b'{"not":"a-list"}', b'[{"name":""}]', b'not-json'):
                _Handler.profiles_raw = raw
                with self.subTest(raw=raw):
                    with self.assertRaisesRegex(RuntimeError, "invalid profile response"):
                        await provider.list_voices()

    async def test_rejects_non_loopback_userinfo_mixed_dns_and_redirects(self) -> None:
        for url in ("http://192.168.1.2:5001", "http://user:pass@127.0.0.1:5001"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "loopback|credentials"):
                SoVITSFrontTTSProvider(SoVITSFrontConfig(base_url=url))

        with patch(
            "echobot.tts.providers.loopback_transport.socket.getaddrinfo",
            return_value=[
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 5001)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.10", 5001)),
            ],
        ):
            with self.assertRaisesRegex(ValueError, "loopback"):
                SoVITSFrontTTSProvider(SoVITSFrontConfig(base_url="http://localhost:5001"))

        with _Server() as fixture:
            _Handler.profiles_status = 302
            _Handler.redirect_location = "http://127.0.0.1:1/private-canary"
            provider = SoVITSFrontTTSProvider(SoVITSFrontConfig(base_url=fixture.base_url))
            with self.assertRaisesRegex(RuntimeError, "redirect was rejected") as raised:
                await provider.list_voices()
            self.assertNotIn(_Handler.redirect_location, str(raised.exception))

    async def test_ignores_proxy_and_enforces_profile_and_audio_response_limits(self) -> None:
        with _Server() as fixture, patch.dict(
            os.environ,
            {"HTTP_PROXY": "http://provider-body-canary.invalid:9999", "NO_PROXY": ""},
            clear=False,
        ):
            provider = SoVITSFrontTTSProvider(
                SoVITSFrontConfig(
                    base_url=fixture.base_url,
                    max_profiles_bytes=32,
                    max_response_bytes=8,
                )
            )
            with self.assertRaisesRegex(RuntimeError, "profile response exceeded size limit"):
                await provider.list_voices()

            provider = SoVITSFrontTTSProvider(
                SoVITSFrontConfig(base_url=fixture.base_url, max_response_bytes=8)
            )
            with self.assertRaisesRegex(RuntimeError, "response exceeded size limit"):
                await provider.synthesize(text="safe", options=TTSSynthesisOptions(voice="罐老师"))

    async def test_content_types_http_errors_and_bodies_are_sanitized(self) -> None:
        with _Server() as fixture:
            provider = SoVITSFrontTTSProvider(SoVITSFrontConfig(base_url=fixture.base_url))
            _Handler.profiles_type = "text/plain"
            _Handler.profiles_raw = b"private-profile-body-canary"
            with self.assertRaisesRegex(RuntimeError, "unsupported profile content type") as raised:
                await provider.list_voices()
            self.assertNotIn("private-profile-body-canary", str(raised.exception))
            self.assertNotIn(fixture.base_url, str(raised.exception))

        with _Server() as fixture:
            provider = SoVITSFrontTTSProvider(SoVITSFrontConfig(base_url=fixture.base_url))
            _Handler.tts_status = 500
            _Handler.tts_type = "application/json"
            _Handler.tts_body = b' {"error":"provider-body-canary"}'
            with self.assertRaisesRegex(RuntimeError, "request failed with HTTP 500") as raised:
                await provider.synthesize(
                    text="private-text-canary", options=TTSSynthesisOptions(voice="罐老师")
                )
            message = str(raised.exception)
            self.assertNotIn("provider-body-canary", message)
            self.assertNotIn("private-text-canary", message)
            self.assertNotIn(fixture.base_url, message)

        with _Server() as fixture:
            provider = SoVITSFrontTTSProvider(SoVITSFrontConfig(base_url=fixture.base_url))
            _Handler.tts_type = "application/json"
            with self.assertRaisesRegex(RuntimeError, "unsupported audio content type"):
                await provider.synthesize(text="safe", options=TTSSynthesisOptions(voice="罐老师"))
