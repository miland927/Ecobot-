from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
from dataclasses import dataclass
from urllib.parse import urlsplit

REDIRECT_STATUSES = {301, 302, 303, 307, 308}


@dataclass(frozen=True, slots=True)
class ValidatedEndpoint:
    scheme: str
    hostname: str
    port: int
    path: str


class PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, hostname: str, address: str, port: int, *, timeout: float) -> None:
        super().__init__(hostname, port, timeout=timeout)
        self._address = address

    def connect(self) -> None:
        self.sock = socket.create_connection(
            (self._address, self.port),
            self.timeout,
            self.source_address,
        )


class PinnedHTTPSConnection(http.client.HTTPSConnection):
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
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)


def validate_loopback_endpoint(url: str, *, provider_label: str) -> ValidatedEndpoint:
    parsed = urlsplit(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"{provider_label} endpoint must be an HTTP(S) loopback URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"{provider_label} endpoint must not contain credentials")
    if parsed.fragment:
        raise ValueError(f"{provider_label} endpoint must not contain a fragment")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        raise ValueError(f"{provider_label} endpoint has an invalid port") from None
    resolve_loopback_addresses(parsed.hostname, port, provider_label=provider_label)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return ValidatedEndpoint(parsed.scheme, parsed.hostname, port, path)


def resolve_loopback_addresses(
    hostname: str,
    port: int,
    *,
    provider_label: str,
) -> tuple[str, ...]:
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise ValueError(f"{provider_label} endpoint could not be resolved") from None
    addresses = tuple(dict.fromkeys(info[4][0] for info in infos))
    if not addresses or any(not ipaddress.ip_address(address).is_loopback for address in addresses):
        raise ValueError(f"{provider_label} endpoint must resolve only to loopback addresses")
    return addresses
