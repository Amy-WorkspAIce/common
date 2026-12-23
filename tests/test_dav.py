import base64
import hashlib
import xml.etree.ElementTree as ET

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from amy_common.dav import Collection, DavError, DavStore, dav_router

NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav", "card": "urn:ietf:params:xml:ns:carddav",
      "cs": "http://calendarserver.org/ns/"}  # fmt: skip

IOS_PRINCIPAL = b"""<?xml version="1.0" encoding="UTF-8"?>
<A:propfind xmlns:A="DAV:"><A:prop><A:current-user-principal/><A:principal-URL/>
<A:resourcetype/></A:prop></A:propfind>"""

IOS_HOME = b"""<?xml version="1.0" encoding="UTF-8"?>
<A:propfind xmlns:A="DAV:" xmlns:B="urn:ietf:params:xml:ns:caldav">
<A:prop><B:calendar-home-set/><A:displayname/><B:calendar-user-address-set/></A:prop>
</A:propfind>"""

DAVX5_COLLECTIONS = b"""<propfind xmlns="DAV:" xmlns:CAL="urn:ietf:params:xml:ns:caldav"
 xmlns:CS="http://calendarserver.org/ns/" xmlns:ICAL="http://apple.com/ns/ical/"><prop>
<resourcetype/><displayname/><current-user-privilege-set/><ICAL:calendar-color/>
<CAL:supported-calendar-component-set/><CS:getctag/><sync-token/></prop></propfind>"""

DAVX5_ETAGS = b"""<propfind xmlns="DAV:"><prop><resourcetype/><getetag/></prop></propfind>"""

TB_MULTIGET = """<C:calendar-multiget xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
<D:prop><D:getetag/><C:calendar-data/></D:prop><D:href>{href}</D:href>
<D:href>/dav/home/sam/work/missing.ics</D:href></C:calendar-multiget>"""

IOS_QUERY = b"""<B:calendar-query xmlns:B="urn:ietf:params:xml:ns:caldav"><A:prop xmlns:A="DAV:">
<A:getetag/><A:getcontenttype/></A:prop><B:filter><B:comp-filter name="VCALENDAR">
<B:comp-filter name="VEVENT"><B:time-range start="20261101T000000Z"/></B:comp-filter>
</B:comp-filter></B:filter></B:calendar-query>"""

SYNC = """<sync-collection xmlns="DAV:"><sync-token>{token}</sync-token><sync-level>1</sync-level>
<prop><getetag/></prop></sync-collection>"""

EVENT = (
    "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:{uid}\r\nSUMMARY:{title}\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)


class Fake:
    kind = "caldav"
    extension = ".ics"
    content_type = "text/calendar; charset=utf-8"

    def __init__(self):
        self.people = {"sam"}
        self.data = {"work": {"e1": EVENT.format(uid="e1", title="Standup")}, "feed": {}}
        self.acted = None

    def act(self, username):
        self.acted = username
        return username in self.people

    async def collections(self, username):
        return [Collection("work", "Work", color="#ff0000"), Collection("feed", "Feed", True)]

    async def items(self, username, collection):
        return {
            i: hashlib.sha256(b.encode()).hexdigest()[:12] for i, b in self.data[collection].items()
        }

    async def get(self, username, collection, item_id):
        return self.data[collection].get(item_id)

    async def put(self, username, collection, item_id, body):
        if "BEGIN:VCALENDAR" not in body:
            raise DavError("Not a calendar.", 415)
        item_id = item_id or body.split("UID:")[1].split("\r\n")[0] + "-x"
        self.data[collection][item_id] = body
        return item_id

    async def delete(self, username, collection, item_id):
        self.data[collection].pop(item_id)


def make(tmp_path):
    fake = Fake()
    store = DavStore(tmp_path / "dav.db")
    app = FastAPI()
    who = {"name": "sam"}

    async def require(request: Request):
        return None

    app.include_router(dav_router(fake, store, "Calendar", require, lambda: who["name"]))
    return fake, store, TestClient(app), who


def sync(token):
    return SYNC.format(token=token).encode()


def auth(user, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def xml(r):
    return ET.fromstring(r.content)  # noqa: S314


def test_app_passwords(tmp_path):
    _, store, c, who = make(tmp_path)
    made = c.post("/api/dav/passwords", json={"label": "iPhone"}).json()
    assert made["username"] == "sam" and len(made["password"]) == 24
    listed = c.get("/api/dav").json()
    assert listed["path"] == "/dav/" and listed["passwords"][0]["label"] == "iPhone"
    assert "password" not in listed["passwords"][0] and "hash" not in listed["passwords"][0]
    assert store.check("sam", made["password"].upper())
    assert not store.check("sam", "wrong") and not store.check("kim", made["password"])
    assert c.delete(f"/api/dav/passwords/{made['id']}").status_code == 204
    assert not store.check("sam", made["password"])
    who["name"] = None
    assert c.get("/api/dav").status_code == 403


def test_sign_in(tmp_path):
    fake, store, c, _ = make(tmp_path)
    _, pw = store.create_password("sam", "x")
    r = c.request("PROPFIND", "/dav/", content=IOS_PRINCIPAL)
    assert r.status_code == 401 and "Basic" in r.headers["www-authenticate"]
    assert c.request("PROPFIND", "/dav/", headers=auth("sam", "nope")).status_code == 401
    fake.people.clear()
    assert c.request("PROPFIND", "/dav/", headers=auth("sam", pw)).status_code == 401
    for _ in range(12):
        store.check("kim", "guess")
    _, kim_pw = store.create_password("kim", "x")
    assert not store.check("kim", kim_pw)


def test_discovery(tmp_path):
    _, store, c, _ = make(tmp_path)
    _, pw = store.create_password("sam", "x")
    h = auth("sam", pw)
    r = c.request("PROPFIND", "/.well-known/caldav", headers=h, follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/dav/"
    r = c.request("PROPFIND", "/dav/", headers=h | {"Depth": "0"}, content=IOS_PRINCIPAL)
    assert r.status_code == 207
    assert xml(r).find(".//d:current-user-principal/d:href", NS).text == "/dav/principals/sam/"
    r = c.request("PROPFIND", "/dav/principals/sam/", headers=h, content=IOS_HOME)
    doc = xml(r)
    assert doc.find(".//c:calendar-home-set/d:href", NS).text == "/dav/home/sam/"
    assert doc.find(".//d:propstat[d:status='HTTP/1.1 404 Not Found']", NS) is not None
    assert c.request("PROPFIND", "/dav/principals/kim/", headers=h).status_code == 403
    r = c.request("PROPFIND", "/dav/home/sam/", headers=h | {"Depth": "1"},
                  content=DAVX5_COLLECTIONS)  # fmt: skip
    hrefs = [e.text for e in xml(r).findall(".//d:response/d:href", NS)]
    assert hrefs == ["/dav/home/sam/", "/dav/home/sam/work/", "/dav/home/sam/feed/"]
    work = [e for e in xml(r).findall(".//d:response", NS)
            if e.find("d:href", NS).text.endswith("/work/")][0]  # fmt: skip
    assert work.find(".//d:resourcetype/c:calendar", NS) is not None
    assert work.find(".//d:current-user-privilege-set//d:write", NS) is not None
    assert work.find(".//cs:getctag", NS).text == work.find(".//d:sync-token", NS).text
    feed = [e for e in xml(r).findall(".//d:response", NS)
            if e.find("d:href", NS).text.endswith("/feed/")][0]  # fmt: skip
    assert feed.find(".//d:current-user-privilege-set//d:write", NS) is None
    assert c.request("OPTIONS", "/dav/").headers["dav"].startswith("1, 3")


def test_items_and_reports(tmp_path):
    fake, store, c, _ = make(tmp_path)
    _, pw = store.create_password("sam", "x")
    h = auth("sam", pw)
    r = c.request("PROPFIND", "/dav/home/sam/work/", headers=h | {"Depth": "1"},
                  content=DAVX5_ETAGS)  # fmt: skip
    items = [e for e in xml(r).findall(".//d:response", NS) if e.find(".//d:getetag", NS).text]
    assert [e.find("d:href", NS).text for e in items] == ["/dav/home/sam/work/e1.ics"]
    r = c.get("/dav/home/sam/work/e1.ics", headers=h)
    assert r.status_code == 200 and "Standup" in r.text and r.headers["etag"].startswith('"')
    body = TB_MULTIGET.format(href="/dav/home/sam/work/e1.ics").encode()
    r = c.request("REPORT", "/dav/home/sam/work/", headers=h | {"Depth": "1"}, content=body)
    doc = xml(r)
    assert "Standup" in doc.find(".//c:calendar-data", NS).text
    assert doc.find(".//d:response[d:status='HTTP/1.1 404 Not Found']", NS) is not None
    r = c.request("REPORT", "/dav/home/sam/work/", headers=h, content=IOS_QUERY)
    assert len(xml(r).findall(".//d:response", NS)) == 1
    assert c.get("/dav/home/kim/work/e1.ics", headers=h).status_code == 404


def test_put_delete_and_sync(tmp_path):
    fake, store, c, _ = make(tmp_path)
    _, pw = store.create_password("sam", "x")
    h = auth("sam", pw)
    r = c.request("REPORT", "/dav/home/sam/work/", headers=h, content=sync(""))
    first = xml(r).find("d:sync-token", NS).text
    assert len(xml(r).findall("d:response", NS)) == 1
    new = EVENT.format(uid="ABC-123", title="Dentist")
    r = c.put("/dav/home/sam/work/ABC-123.ics", headers=h | {"If-None-Match": "*"}, content=new)
    assert r.status_code == 201 and fake.data["work"]["ABC-123-x"] == new
    assert c.get("/dav/home/sam/work/ABC-123.ics", headers=h).text == new
    again = c.put("/dav/home/sam/work/ABC-123.ics", headers=h | {"If-None-Match": "*"}, content=new)
    assert again.status_code == 412
    etag = c.get("/dav/home/sam/work/ABC-123.ics", headers=h).headers["etag"]
    stale = c.put("/dav/home/sam/work/ABC-123.ics", headers=h | {"If-Match": '"old"'}, content=new)
    assert stale.status_code == 412
    changed = EVENT.format(uid="ABC-123", title="Dentist at 3")
    r = c.put("/dav/home/sam/work/ABC-123.ics", headers=h | {"If-Match": etag}, content=changed)
    assert r.status_code == 204 and fake.data["work"]["ABC-123-x"] == changed
    assert c.put("/dav/home/sam/work/x.ics", headers=h, content="junk").status_code == 415
    assert c.put("/dav/home/sam/feed/x.ics", headers=h, content=new).status_code == 403
    r = c.request("REPORT", "/dav/home/sam/work/", headers=h,
                  content=sync(first))  # fmt: skip
    hrefs = [e.find("d:href", NS).text for e in xml(r).findall("d:response", NS)]
    assert hrefs == ["/dav/home/sam/work/ABC-123.ics"]
    second = xml(r).find("d:sync-token", NS).text
    nope = h | {"If-Match": '"nope"'}
    assert c.delete("/dav/home/sam/work/e1.ics", headers=nope).status_code == 412
    assert c.delete("/dav/home/sam/work/e1.ics", headers=h).status_code == 204
    r = c.request("REPORT", "/dav/home/sam/work/", headers=h,
                  content=sync(second))  # fmt: skip
    gone = xml(r).find("d:response", NS)
    assert gone.find("d:href", NS).text == "/dav/home/sam/work/e1.ics"
    assert gone.find("d:status", NS).text == "HTTP/1.1 404 Not Found"
    r = c.request("REPORT", "/dav/home/sam/work/", headers=h,
                  content=sync("http://amy-workspaice/sync/unknown"))  # fmt: skip
    assert r.status_code == 403 and b"valid-sync-token" in r.content
    assert c.request("MKCALENDAR", "/dav/home/sam/new/", headers=h).status_code == 403
    r = c.request("PROPPATCH", "/dav/home/sam/work/", headers=h,
                  content=b'<d:propertyupdate xmlns:d="DAV:"><d:set><d:prop><d:displayname>X'
                  b"</d:displayname></d:prop></d:set></d:propertyupdate>")  # fmt: skip
    assert r.status_code == 207 and b"403 Forbidden" in r.content
    store.forget_person("sam")
    assert not store.check("sam", pw)


def test_refuses_entities(tmp_path):
    _, store, c, _ = make(tmp_path)
    _, pw = store.create_password("sam", "x")
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><propfind xmlns="DAV:"/>'
    r = c.request("PROPFIND", "/dav/", headers=auth("sam", pw), content=bomb)
    assert r.status_code == 400


def test_keeps_client_uid(tmp_path):
    fake, store, c, _ = make(tmp_path)
    _, pw = store.create_password("sam", "x")
    h = auth("sam", pw)
    body = (
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:phone-\r\n made-uid\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    assert c.put("/dav/home/sam/work/p.ics", headers=h, content=body).status_code == 201
    item = next(i for i in fake.data["work"] if i != "e1")
    fake.data["work"][item] = EVENT.format(uid="server-id", title="Swapped")
    got = c.get("/dav/home/sam/work/p.ics", headers=h).text
    assert "UID:phone-made-uid\r\n" in got and "server-id" not in got
    assert c.delete("/dav/home/sam/work/p.ics", headers=h).status_code == 204
    assert store.uid_of("sam/work", item) is None
