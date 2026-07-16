from __future__ import annotations

import json
import os
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from echobot.tts import TTSSynthesisOptions, TTSSynthesisRequestContext
from echobot.tts.providers.gpt_sovits import (
    GPTSoVITSConfig,
    GPTSoVITSProfile,
    GPTSoVITSTTSProvider,
)


class _FixtureHandler(BaseHTTPRequestHandler):
    response_status = 200
    response_type = "audio/wav"
    response_body = b"RIFF-fixture-audio"
    redirect_location = ""
    request_payload: dict[str, object] = {}
    request_id = ""
    proxy_canary_seen = False

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("content-length", "0"))
        type(self).request_payload = json.loads(self.rfile.read(length).decode("utf-8"))
        type(self).request_id = self.headers.get("X-Request-ID", "")
        self.send_response(type(self).response_status)
        self.send_header("Content-Type", type(self).response_type)
        if type(self).redirect_location:
            self.send_header("Location", type(self).redirect_location)
        self.end_headers()
        self.wfile.write(type(self).response_body)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


class _FixtureServer:
    def __enter__(self):
        _FixtureHandler.response_status = 200
        _FixtureHandler.response_type = "audio/wav"
        _FixtureHandler.response_body = b"RIFF-fixture-audio"
        _FixtureHandler.redirect_location = ""
        _FixtureHandler.request_payload = {}
        _FixtureHandler.request_id = ""
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        host, port = self.server.server_address
        self.url = f"http://{host}:{port}/tts"
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class GPTSoVITSProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_profile_payload_and_request_context_use_existing_contract(self) -> None:
        with _FixtureServer() as fixture:
            provider = GPTSoVITSTTSProvider(
                GPTSoVITSConfig(
                    profiles={
                        "demo": GPTSoVITSProfile(
                            profile_id="demo",
                            display_name="Demo Voice",
                            endpoint=fixture.url,
                            reference_audio_path="fixture/reference.wav",
                            reference_text="参考文本",
                            text_language="zh",
                            prompt_language="zh",
                        )
                    },
                    default_profile_id="demo",
                )
            )
            speech = await provider.synthesize_with_context(
                text="你好。",
                options=TTSSynthesisOptions(voice="demo"),
                request_context=TTSSynthesisRequestContext(
                    turn_id="123e4567-e89b-42d3-a456-426614174000",
                    segment_sequence=2,
                ),
            )

        self.assertEqual(b"RIFF-fixture-audio", speech.audio_bytes)
        self.assertEqual("demo", speech.voice)
        self.assertEqual("123e4567-e89b-42d3-a456-426614174000:2", _FixtureHandler.request_id)
        self.assertEqual(
            {
                "text": "你好。",
                "text_lang": "zh",
                "ref_audio_path": "fixture/reference.wav",
                "prompt_lang": "zh",
                "prompt_text": "参考文本",
                "text_split_method": "cut5",
                "batch_size": 1,
                "media_type": "wav",
                "streaming_mode": False,
            },
            _FixtureHandler.request_payload,
        )

    async def test_profiles_are_exposed_only_as_controlled_ids(self) -> None:
        provider = GPTSoVITSTTSProvider(
            GPTSoVITSConfig(
                profiles={
                    "demo": GPTSoVITSProfile(
                        profile_id="demo",
                        display_name="Demo Voice",
                        endpoint="http://127.0.0.1:9880/tts",
                        reference_audio_path="D:/private/reference.wav",
                        reference_text="private reference text",
                    )
                },
                default_profile_id="demo",
            )
        )
        voices = await provider.list_voices()
        serialized = repr(voices)
        self.assertEqual("demo", voices[0].short_name)
        self.assertEqual("Demo Voice", voices[0].display_name)
        self.assertNotIn("D:/private", serialized)
        self.assertNotIn("private reference text", serialized)

    async def test_rejects_non_loopback_mixed_dns_userinfo_and_redirects(self) -> None:
        invalid_endpoints = [
            "http://192.168.1.2:9880/tts",
            "http://user:password@127.0.0.1:9880/tts",
        ]
        for endpoint in invalid_endpoints:
            with self.subTest(endpoint=endpoint):
                with self.assertRaisesRegex(ValueError, "loopback|credentials"):
                    GPTSoVITSTTSProvider(
                        GPTSoVITSConfig(
                            profiles={
                                "demo": GPTSoVITSProfile("demo", "Demo", endpoint, "ref.wav", "")
                            },
                            default_profile_id="demo",
                        )
                    )

        with patch(
            "echobot.tts.providers.loopback_transport.socket.getaddrinfo",
            return_value=[
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 9880)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.9", 9880)),
            ],
        ):
            with self.assertRaisesRegex(ValueError, "loopback"):
                GPTSoVITSTTSProvider(
                    GPTSoVITSConfig(
                        profiles={
                            "demo": GPTSoVITSProfile("demo", "Demo", "http://localhost:9880/tts", "ref.wav", "")
                        },
                        default_profile_id="demo",
                    )
                )

        with _FixtureServer() as fixture:
            _FixtureHandler.response_status = 302
            _FixtureHandler.redirect_location = "http://127.0.0.1:1/private"
            provider = _provider_for_url(fixture.url)
            with self.assertRaisesRegex(RuntimeError, "redirect was rejected") as raised:
                await provider.synthesize(text="hello", options=TTSSynthesisOptions(voice="demo"))
            self.assertNotIn(_FixtureHandler.redirect_location, str(raised.exception))

    async def test_ignores_system_proxy_and_revalidates_before_connect(self) -> None:
        with _FixtureServer() as fixture, patch.dict(
            os.environ,
            {
                "HTTP_PROXY": "http://proxy-canary.invalid:9999",
                "HTTPS_PROXY": "http://proxy-canary.invalid:9999",
                "ALL_PROXY": "http://proxy-canary.invalid:9999",
            },
        ):
            provider = _provider_for_url(fixture.url)
            speech = await provider.synthesize(text="hello", options=TTSSynthesisOptions(voice="demo"))
        self.assertEqual(b"RIFF-fixture-audio", speech.audio_bytes)

    async def test_connects_to_the_revalidated_address_without_resolving_again(self) -> None:
        with _FixtureServer() as fixture:
            port = fixture.server.server_address[1]
            provider = _provider_for_url(f"http://localhost:{port}/tts")
            with patch(
                "echobot.tts.providers.loopback_transport.socket.getaddrinfo",
                return_value=[
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
                ],
            ) as resolver:
                speech = await provider.synthesize(
                    text="hello",
                    options=TTSSynthesisOptions(voice="demo"),
                )
        self.assertEqual(b"RIFF-fixture-audio", speech.audio_bytes)
        self.assertEqual(2, resolver.call_count)
        self.assertEqual("localhost", resolver.call_args_list[0].args[0])
        self.assertEqual("127.0.0.1", resolver.call_args_list[1].args[0])

    async def test_non_success_and_empty_audio_use_whitelisted_errors(self) -> None:
        with _FixtureServer() as fixture:
            _FixtureHandler.response_status = 500
            _FixtureHandler.response_body = b"provider-body-canary"
            provider = _provider_for_url(fixture.url)
            with self.assertRaisesRegex(RuntimeError, "request failed with HTTP 500") as raised:
                await provider.synthesize(text="private prompt")
            self.assertNotIn("provider-body-canary", str(raised.exception))
            self.assertNotIn("private prompt", str(raised.exception))
            self.assertNotIn(fixture.url, str(raised.exception))

        with _FixtureServer() as fixture:
            _FixtureHandler.response_body = b""
            provider = _provider_for_url(fixture.url)
            with self.assertRaisesRegex(RuntimeError, "returned empty audio"):
                await provider.synthesize(text="private prompt")

    async def test_rejects_unsafe_content_oversize_and_sanitizes_errors(self) -> None:
        with _FixtureServer() as fixture:
            provider = _provider_for_url(fixture.url, max_response_bytes=4)
            with self.assertRaisesRegex(RuntimeError, "response exceeded size limit"):
                await provider.synthesize(text="private prompt", options=TTSSynthesisOptions(voice="demo"))

        with _FixtureServer() as fixture:
            _FixtureHandler.response_type = "application/json"
            _FixtureHandler.response_body = b'{"error":"provider-body-canary"}'
            provider = _provider_for_url(fixture.url)
            with self.assertRaisesRegex(RuntimeError, "unsupported audio content type") as raised:
                await provider.synthesize(text="private prompt", options=TTSSynthesisOptions(voice="demo"))
            text = str(raised.exception)
            self.assertNotIn("provider-body-canary", text)
            self.assertNotIn("private prompt", text)
            self.assertNotIn(fixture.url, text)


def _provider_for_url(url: str, *, max_response_bytes: int = 1024) -> GPTSoVITSTTSProvider:
    return GPTSoVITSTTSProvider(
        GPTSoVITSConfig(
            profiles={
                "demo": GPTSoVITSProfile("demo", "Demo", url, "fixture/ref.wav", "reference")
            },
            default_profile_id="demo",
            max_response_bytes=max_response_bytes,
        )
    )
