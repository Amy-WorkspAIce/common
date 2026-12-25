import asyncio
import ipaddress

import httpx
import pytest

from amy_common.fetch import Allow, FetchError, allow_hosts, check, is_public, safe_fetch

PUBLIC = "93.184.215.14"


def resolver(table: dict[str, list[str]]):
    calls: list[str] = []

    async def resolve(host: str, port: int) -> list[str]:
        calls.append(host)
        if host not in table:
            raise OSError("no such host")
        return table[host]

    resolve.calls = calls
    return resolve


def rebinding(host: str):
    """Answers a public address the first time and a private one after that."""
    answers = iter([[PUBLIC]] + [["192.168.50.132"]] * 10)

    async def resolve(name: str, port: int) -> list[str]:
        assert name == host
        return next(answers)

    return resolve


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.50.132",
        "169.254.169.254",
        "100.64.0.1",
        "100.100.100.100",
        "100.101.102.103",
        "0" + ".0.0.0",
        "224.0.0.1",
        "240.0.0.1",
        "::1",
        "fe80::1",
        "fc00::1",
        "fd7a:115c:a1e0::1",
        "::ffff:10.0.0.1",
        "::ffff:127.0.0.1",
        "64:ff9b::a00:1",
        "2002:c0a8:101::1",
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",
        "ff02::1",
        "::",
    ],
)
def test_private_and_special_addresses_are_not_public(address):
    assert not is_public(ipaddress.ip_address(address))


@pytest.mark.parametrize(
    "address", [PUBLIC, "8.8.8.8", "2606:4700:4700::1111", "64:ff9b::808:808", "::ffff:8.8.8.8"]
)
def test_public_addresses(address):
    assert is_public(ipaddress.ip_address(address))


def test_connects_to_the_checked_address_with_the_name_kept():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text="BEGIN:VCALENDAR")

    async def go():
        async with client(handler) as http:
            return await safe_fetch(
                "https://cal.example.com/a.ics?x=1",
                http=http,
                resolver=resolver({"cal.example.com": [PUBLIC]}),
            )

    got = run(go())
    assert got.ok and got.text == "BEGIN:VCALENDAR"
    assert got.url == "https://cal.example.com/a.ics?x=1"
    (request,) = seen
    assert request.url.host == PUBLIC
    assert request.url.path == "/a.ics" and request.url.query == b"x=1"
    assert request.headers["host"] == "cal.example.com"
    assert request.extensions["sni_hostname"] == "cal.example.com"


def test_dns_rebinding_never_reaches_the_private_address():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(200, text="ok")

    async def go():
        async with client(handler) as http:
            for _ in range(3):
                await safe_fetch(
                    "http://rebind.example/", http=http, resolver=rebinding("rebind.example")
                )

    run(go())
    assert seen == [PUBLIC, PUBLIC, PUBLIC]


def test_a_name_that_rebinds_between_redirects_is_refused():
    resolve = rebinding("evil.example")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://evil.example/again"})

    async def go():
        async with client(handler) as http:
            await safe_fetch("http://evil.example/", http=http, resolver=resolve)

    with pytest.raises(FetchError, match="inside your network"):
        run(go())


def test_any_private_answer_refuses_the_name():
    async def go():
        await safe_fetch(
            "https://mixed.example/",
            http=client(lambda r: httpx.Response(200)),
            resolver=resolver({"mixed.example": [PUBLIC, "10.0.0.5"]}),
        )

    with pytest.raises(FetchError, match="mixed.example is inside your network"):
        run(go())


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8530/",
        "http://[::1]/",
        "http://[::ffff:192.168.1.1]/",
        "http://100.100.100.100/",
        "http://169.254.169.254/latest/meta-data/",
    ],
)
def test_private_address_literals_are_refused(url):
    with pytest.raises(FetchError, match="inside your network"):
        run(safe_fetch(url, http=client(lambda r: httpx.Response(200))))


def test_redirect_to_a_private_address_is_refused():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(301, headers={"location": "http://192.168.50.132:8480/api"})

    async def go():
        async with client(handler) as http:
            await safe_fetch(
                "https://short.example/x", http=http, resolver=resolver({"short.example": [PUBLIC]})
            )

    with pytest.raises(FetchError, match="192.168.50.132 is inside your network"):
        run(go())


def test_relative_redirects_are_followed_and_limited():
    hops = []

    def handler(request: httpx.Request) -> httpx.Response:
        hops.append(request.url.path)
        if len(hops) < 3:
            return httpx.Response(302, headers={"location": f"/step{len(hops)}"})
        return httpx.Response(200, text="done")

    async def go(limit):
        async with client(handler) as http:
            return await safe_fetch(
                "https://r.example/start",
                http=http,
                max_redirects=limit,
                resolver=resolver({"r.example": [PUBLIC]}),
            )

    got = run(go(3))
    assert got.text == "done" and got.url == "https://r.example/step2"
    assert hops == ["/start", "/step1", "/step2"]
    hops.clear()
    with pytest.raises(FetchError, match="redirects too many times"):
        run(go(1))


def test_post_is_sent_once_and_redirects_not_followed():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.content))
        return httpx.Response(307, headers={"location": "https://elsewhere.example/"})

    async def go():
        async with client(handler) as http:
            return await safe_fetch(
                "https://ntfy.example/topic",
                http=http,
                method="POST",
                content=b"hello",
                headers={"Title": "Hi"},
                resolver=resolver({"ntfy.example": [PUBLIC]}),
            )

    got = run(go())
    assert got.status == 307 and seen == [("POST", b"hello")]


def test_size_limit_and_truncate():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 5000)

    async def go(**kw):
        async with client(handler) as http:
            return await safe_fetch(
                "https://big.example/",
                http=http,
                max_bytes=1000,
                resolver=resolver({"big.example": [PUBLIC]}),
                **kw,
            )

    with pytest.raises(FetchError, match="more than"):
        run(go())
    cut = run(go(truncate=True))
    assert cut.truncated and len(cut.content) == 1000


def test_timeout_covers_the_whole_fetch():
    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"a"
            await asyncio.sleep(5)
            yield b"b"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=Slow())

    async def go():
        async with client(handler) as http:
            await safe_fetch(
                "https://slow.example/",
                http=http,
                timeout=0.2,
                resolver=resolver({"slow.example": [PUBLIC]}),
            )

    with pytest.raises(FetchError, match="longer than 0.2 seconds"):
        run(go())


def test_allow_list_names_ranges_and_everything():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, text="ok")

    table = {
        "nas.lan": ["192.168.50.10"],
        "photos.nas.lan": ["192.168.50.11"],
        "immich": ["172.18.0.9"],
    }

    async def go(url, allow):
        async with client(handler) as http:
            return await safe_fetch(url, http=http, allow=allow, resolver=resolver(table))

    assert run(go("http://photos.nas.lan/x", ["nas.lan"])).ok
    assert seen[-1] == "http://photos.nas.lan/x"
    assert run(go("http://192.168.50.132:2283/api", ["192.168.50.0/24"])).ok
    assert run(go("http://immich:2283/api", Allow.parse("172.18.0.0/16"))).ok
    assert seen[-1] == "http://172.18.0.9:2283/api"
    assert run(go("http://127.0.0.1/", "*")).ok
    with pytest.raises(FetchError):
        run(go("http://10.0.0.1/", ["192.168.50.0/24"]))


def test_allow_hosts_reads_the_shared_setting_and_aliases():
    env = {
        "AMY_FETCH_ALLOW_HOSTS": "nas.lan, 192.168.50.0/24",
        "AMY_CALENDAR_ALLOW_HOSTS": "cal.lan",
    }
    allow = allow_hosts("AMY_CALENDAR_ALLOW_HOSTS", extra="extra.lan", env=env)
    assert allow.host("nas.lan") and allow.host("x.cal.lan") and allow.host("extra.lan")
    assert allow.host("192.168.50.7") and not allow.host("10.0.0.1")
    assert not allow_hosts(env={})


def test_webcal_and_bad_addresses():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.scheme)
        return httpx.Response(200, text="ok")

    async def go(url, **kw):
        async with client(handler) as http:
            return await safe_fetch(
                url, http=http, resolver=resolver({"c.example": [PUBLIC]}), **kw
            )

    got = run(go("webcal://c.example/feed", webcal=True))
    assert seen == ["https"] and got.url == "https://c.example/feed"
    for bad in ("ftp://c.example/", "file:///etc/passwd", "webcal://c.example/", "nope"):
        with pytest.raises(FetchError):
            run(go(bad))
    with pytest.raises(FetchError, match="Couldn't find"):
        run(go("https://missing.example/"))


def test_pinned_target_keeps_port_and_ipv6():
    v6 = resolver({"v6.example": ["2606:4700:4700::1111"]})
    target = run(check("https://v6.example:8443/p", resolver=v6))
    assert target.url == "https://[2606:4700:4700::1111]:8443/p"
    assert target.headers == {"Host": "v6.example:8443"}
    assert target.extensions == {"sni_hostname": "v6.example"}


def test_the_message_names_the_app():
    with pytest.raises(FetchError, match="so Calendar won't reach it"):
        run(check("http://10.0.0.1/", who="Calendar"))
