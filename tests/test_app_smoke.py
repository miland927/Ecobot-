from __future__ import annotations

import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import uvicorn

from echobot.app import create_app
from echobot.runtime.bootstrap import RuntimeOptions
from tests.test_app_api import (
    build_test_asr_service,
    build_test_context,
    build_test_tts_service,
)


class AppStartupSmokeTests(unittest.TestCase):
    def test_loopback_server_starts_serves_health_and_stops(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            listener = _loopback_listener()
            port = int(listener.getsockname()[1])
            app = create_app(
                runtime_options=RuntimeOptions(
                    workspace=workspace,
                    no_tools=True,
                    no_skills=True,
                    no_memory=True,
                    no_heartbeat=True,
                ),
                channel_config_path=workspace / ".echobot" / "channels.json",
                context_builder=build_test_context,
                tts_service_builder=build_test_tts_service,
                asr_service_builder=build_test_asr_service,
            )
            server = uvicorn.Server(
                uvicorn.Config(
                    app,
                    host="127.0.0.1",
                    port=port,
                    access_log=False,
                    log_config=None,
                )
            )
            thread = threading.Thread(
                target=server.run,
                kwargs={"sockets": [listener]},
                name="echobot-smoke-server",
            )
            thread.start()
            try:
                health = _wait_for_http(port, "/api/health")
                web = _wait_for_http(port, "/web")
                self.assertIn('"status":"ok"', health)
                self.assertIn("<!doctype html>", web.lower())
            finally:
                server.should_exit = True
                thread.join(timeout=10)

            self.assertFalse(thread.is_alive(), "Loopback smoke server did not stop cleanly")
            self.assertTrue(listener.fileno() == -1, "Loopback listener was not closed")
            with self.assertRaises((OSError, URLError)):
                urlopen(f"http://127.0.0.1:{port}/api/health", timeout=0.5)


def _loopback_listener() -> socket.socket:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    return listener


def _wait_for_http(port: int, path: str) -> str:
    deadline = time.monotonic() + 10
    url = f"http://127.0.0.1:{port}{path}"
    while time.monotonic() < deadline:
        try:
            with urlopen(url, timeout=0.5) as response:
                if response.status == 200:
                    return response.read().decode("utf-8")
        except (OSError, URLError):
            time.sleep(0.05)
    raise AssertionError("Loopback smoke server did not become ready")
