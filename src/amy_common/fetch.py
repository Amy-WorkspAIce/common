"""Fetching an address a person or a document supplied, without reaching into the server's network.

Calendar subscriptions, ntfy topics, links to attach, images to import and the pages Amy reads
are all addresses someone typed. Every app fetches them through ``safe_fetch``, so the rules are
the same everywhere (AMY-191):

- Only ``http`` and ``https`` (``webcal://`` read as https where asked).
- The name is **resolved once**. Every address it resolves to must be a public internet address:
  not loopback, private, link-local, carrier-grade NAT (``100.64.0.0/10``, which is also where
  Tailscale addresses live), multicast, reserved or unspecified; IPv4 inside IPv6 (mapped, NAT64)
  is judged by the IPv4 address, and 6to4 and Teredo tunnels are refused.
- The request then **connects to that exact address**, with the original name in the ``Host``
  header and as the TLS server name, so the certificate is still checked against the name. A
  DNS server that answers "public" for the check and "private" for the connection (DNS
  rebinding) never gets a second lookup to answer.
- Every redirect is checked the same way; at most ``max_redirects``.
- At most ``max_bytes`` of body and ``timeout`` seconds for the whole fetch.

An admin can let the apps reach hosts inside the network with ``AMY_FETCH_ALLOW_HOSTS``: a comma
separated list of names (a name also allows its subdomains), addresses or ranges
(``192.168.50.0/24``), or ``*`` for everything. Older per-app settings (for example
``AMY_CALENDAR_ALLOW_HOSTS``) are read as aliases with ``allow_hosts``. An allowed host is
fetched as is, without pinning, since it may be a name only the suite's own network knows.
"""

import asyncio
import ipaddress
import os
import socket
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import urljoin

import httpx

ALLOW_ENV = "AMY_FETCH_ALLOW_HOSTS"
MAX_BYTES = 2 << 20
TIMEOUT = 10.0
MAX_REDIRECTS = 3
REDIRECTS = (301, 302, 303, 307, 308)
NAT64 = ipaddress.ip_network("64:ff9b::/96")

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Resolver = Callable[[str, int], Awaitable[list[str]]]


class FetchError(ValueError):
    """The address was refused or couldn't be fetched; the message is fit to show a person."""


@dataclass
class Fetched:
    status: int
    headers: httpx.Headers
    content: bytes
    url: str
    truncated: bool = False
    encoding: str | None = None

    @property
    def text(self) -> str:
        return self.content.decode(self.encoding or "utf-8", errors="replace")

    @property
    def ok(self) -> bool:
        return self.status < 400


@dataclass
class Allow:
    """Hosts an admin lets the apps reach even though they're inside the network."""

    names: set[str] = field(default_factory=set)
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = field(default_factory=list)
    everything: bool = False

    @classmethod
    def parse(cls, entries: Iterable[str] | str | None) -> "Allow":
        if isinstance(entries, str):
            entries = entries.split(",")
        allow = cls()
        for raw in entries or ():
            entry = raw.strip().lower().rstrip(".")
            if not entry:
                continue
            if entry == "*":
                allow.everything = True
                continue
            try:
                allow.networks.append(ipaddress.ip_network(entry.strip("[]"), strict=False))
            except ValueError:
                allow.names.add(entry)
        return allow

    def __bool__(self) -> bool:
        return self.everything or bool(self.names or self.networks)

    def __or__(self, other: "Allow | Iterable[str]") -> "Allow":
        other = other if isinstance(other, Allow) else Allow.parse(other)
        return Allow(
            self.names | other.names,
            self.networks + other.networks,
            self.everything or other.everything,
        )

    def host(self, host: str) -> bool:
        if self.everything:
            return True
        host = host.lower().rstrip(".").strip("[]")
        if any(host == n or host.endswith("." + n) for n in self.names):
            return True
        ip = literal(host)
        return ip is not None and self.address(ip)

    def address(self, ip: Address) -> bool:
        return self.everything or any(ip in net for net in self.networks)


def allow_hosts(
    *aliases: str, extra: Iterable[str] | str | None = None, env: dict | None = None
) -> Allow:
    """The admin's allow-list: ``AMY_FETCH_ALLOW_HOSTS``, the app's older settings named in
    ``aliases``, and ``extra`` (an app setting already read)."""
    env = os.environ if env is None else env
    allow = Allow.parse(extra)
    for name in (ALLOW_ENV, *aliases):
        allow = allow | Allow.parse(env.get(name, ""))
    return allow


def literal(host: str) -> Address | None:
    try:
        return ipaddress.ip_address(host.strip("[]").split("%")[0])
    except ValueError:
        return None


def is_public(ip: Address) -> bool:
    """True for an address on the public internet, judging IPv4 carried in IPv6 by the IPv4."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_public(ip.ipv4_mapped)
        if ip in NAT64:
            return is_public(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip.sixtofour is not None or ip.teredo is not None:
            return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_unspecified


async def system_resolver(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


@dataclass
class Target:
    """Where one request goes: the URL to send (an address in place of the name when pinned),
    and the headers and extensions that keep the name for the server and for TLS."""

    url: str
    host: str
    headers: dict[str, str]
    extensions: dict


async def check(
    url: str,
    allow: Allow | None = None,
    resolver: Resolver | None = None,
    who: str = "the app",
    webcal: bool = False,
) -> Target:
    """Check one address and pin it: raises ``FetchError`` if it may not be fetched."""
    allow = allow or Allow()
    url = url.strip()
    if webcal and url.lower().startswith("webcal://"):
        url = "https://" + url[len("webcal://") :]
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, ValueError) as exc:
        raise FetchError("That isn't a web address.") from exc
    if parsed.scheme not in ("http", "https") or not parsed.host:
        starts = "https://, http:// or webcal://" if webcal else "https:// or http://"
        raise FetchError(f"An address starts with {starts}.")
    host = parsed.host
    if allow.host(host):
        return Target(str(parsed), host, {}, {})
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    ip = literal(host)
    if ip is not None:
        found = [ip]
    else:
        try:
            answers = await (resolver or system_resolver)(host, port)
            found = [a for a in (literal(r) for r in answers) if a]
        except OSError as exc:
            raise FetchError(f"Couldn't find {host}.") from exc
        if not found:
            raise FetchError(f"Couldn't find {host}.")
    for address in found:
        if not is_public(address) and not allow.address(address):
            raise FetchError(
                f"{host} is inside your network, so {who} won't reach it. An admin can allow it "
                f"with {ALLOW_ENV}."
            )
    pinned = parsed.copy_with(host=str(found[0]))
    host_header = host if parsed.port is None else f"{host}:{parsed.port}"
    extensions = {"sni_hostname": host} if parsed.scheme == "https" and ip is None else {}
    return Target(str(pinned), host, {"Host": host_header}, extensions)


async def safe_fetch(
    url: str,
    *,
    http: httpx.AsyncClient | None = None,
    allow: Allow | Iterable[str] | None = None,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
    max_bytes: int = MAX_BYTES,
    truncate: bool = False,
    timeout: float = TIMEOUT,
    max_redirects: int = MAX_REDIRECTS,
    follow_redirects: bool | None = None,
    webcal: bool = False,
    who: str = "the app",
    resolver: Resolver | None = None,
) -> Fetched:
    """Fetch an address with the rules above and return its status, headers and body.

    ``http`` is the client to send with (a fresh one if not given). Redirects are followed for
    GET and HEAD unless ``follow_redirects`` says otherwise; a POST is sent once. A body over
    ``max_bytes`` raises ``FetchError``, or is cut there when ``truncate`` is set. Any status
    is returned; check ``ok``."""
    allow = allow if isinstance(allow, Allow) else Allow.parse(allow)
    follow = method.upper() in ("GET", "HEAD") if follow_redirects is None else follow_redirects
    own = http is None
    client = http or httpx.AsyncClient(trust_env=False)
    try:
        async with asyncio.timeout(timeout):
            for _ in range(max_redirects + 1):
                target = await check(url, allow, resolver, who, webcal)
                sent = {**(headers or {}), **target.headers}
                request = client.build_request(
                    method,
                    target.url,
                    headers=sent,
                    content=content,
                    extensions=target.extensions,
                    timeout=timeout,
                )
                try:
                    resp = await client.send(request, stream=True, follow_redirects=False)
                except httpx.HTTPError as exc:
                    raise FetchError(
                        f"Couldn't reach {target.host} ({exc.__class__.__name__})."
                    ) from exc
                try:
                    location = resp.headers.get("location")
                    if follow and resp.status_code in REDIRECTS and location:
                        url = urljoin(_named(url, webcal), location)
                        continue
                    body, cut = bytearray(), False
                    try:
                        async for chunk in resp.aiter_bytes():
                            body += chunk
                            if len(body) > max_bytes:
                                if not truncate:
                                    raise FetchError(
                                        f"{target.host} sent more than {_size(max_bytes)}."
                                    )
                                del body[max_bytes:]
                                cut = True
                                break
                    except httpx.HTTPError as exc:
                        raise FetchError(
                            f"Couldn't read from {target.host} ({exc.__class__.__name__})."
                        ) from exc
                    return Fetched(
                        resp.status_code,
                        resp.headers,
                        bytes(body),
                        _named(url, webcal),
                        cut,
                        resp.charset_encoding,
                    )
                finally:
                    await resp.aclose()
            raise FetchError("The address redirects too many times.")
    except TimeoutError as exc:
        raise FetchError(f"The address took longer than {timeout:g} seconds.") from exc
    finally:
        if own:
            await client.aclose()


def _named(url: str, webcal: bool) -> str:
    url = url.strip()
    if webcal and url.lower().startswith("webcal://"):
        return "https://" + url[len("webcal://") :]
    return url


def _size(n: int) -> str:
    return f"{n / (1 << 20):g} MB" if n >= 1 << 20 else f"{n // 1024} KB"
