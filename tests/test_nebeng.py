import http.cookiejar
import json
import os
import urllib.error
import urllib.parse
import urllib.request

import pytest

import scrapix.nebeng as nebeng_module
from scrapix.nebeng import NebengServer, local_ip


def _make_opener():
    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def _request(opener, url, data=None, headers=None, method=None):
    req = urllib.request.Request(
        url, data=data, headers=headers or {}, method=method
    )
    try:
        with opener.open(req, timeout=5) as res:
            return res.status, dict(res.headers), res.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def _json_request(opener, url, payload=None, method=None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    status, resp_headers, body = _request(
        opener, url, data=data, headers=headers, method=method
    )
    try:
        parsed = json.loads(body.decode("utf-8"))
    except ValueError:
        parsed = None
    return status, resp_headers, parsed, body


def _login(opener, base, pin, username="Andi"):
    status, headers, payload, _ = _json_request(
        opener,
        f"{base}/api/login",
        {"username": username, "pin": pin},
        method="POST",
    )
    assert status == 200, payload
    return payload


def _upload(opener, base, name, content, headers=None):
    url = f"{base}/api/upload?name={urllib.parse.quote(name)}"
    req_headers = {"Content-Type": "application/octet-stream"}
    if headers:
        req_headers.update(headers)
    status, resp_headers, body = _request(
        opener, url, data=content, headers=req_headers, method="POST"
    )
    try:
        parsed = json.loads(body.decode("utf-8"))
    except ValueError:
        parsed = None
    return status, resp_headers, parsed, body


@pytest.fixture
def server(tmp_path):
    srv = NebengServer(tmp_path / "share")
    info = srv.start()
    try:
        yield srv, info
    finally:
        srv.stop()


def test_start_status_and_stop_idempotent(tmp_path):
    share = tmp_path / "share"
    srv = NebengServer(share)
    info = srv.start()
    try:
        assert info["running"] is True
        assert len(info["pin"]) == 6 and info["pin"].isdigit()
        assert isinstance(info["port"], int) and info["port"] > 0
        assert info["url"] == f"http://{local_ip()}:{info['port']}"
        assert share.is_dir()

        again = srv.start()
        assert again == info

        status = srv.status()
        assert status["running"] is True
        assert status["port"] == info["port"]
        assert status["pin"] == info["pin"]
        assert status["url"] == info["url"]
        assert status["share_dir"] == str(share)
        assert status["files"] == []
    finally:
        stopped = srv.stop()
    assert stopped == {"running": False}
    assert srv.stop() == {"running": False}
    status = srv.status()
    assert status["running"] is False
    assert status["port"] == 0
    assert status["pin"] == ""
    assert status["url"] == ""
    assert status["files"] == []


def test_page_assets_and_context_manager(tmp_path):
    srv = NebengServer(tmp_path / "share")
    opener = _make_opener()
    with srv as active:
        assert active is srv
        assert srv.status()["running"] is True
        port = srv.status()["port"]
        base = f"http://127.0.0.1:{port}"
        status, headers, body = _request(opener, f"{base}/")
        assert status == 200
        assert "text/html" in headers["Content-Type"]
        assert "default-src 'self'" in headers["Content-Security-Policy"]
        html = body.decode("utf-8")
        assert "Masuk ke Nebeng" in html
        assert 'id="username"' in html and 'id="pin"' in html
        assert '/nebeng.js' in html and '/nebeng.css' in html
        assert "cdn" not in html.lower()
        assert "onclick=" not in html.lower()

        status, headers, body = _request(opener, f"{base}/nebeng.css")
        assert status == 200 and "text/css" in headers["Content-Type"]
        assert ".navbar" in body.decode("utf-8")

        status, headers, body = _request(opener, f"{base}/nebeng.js")
        assert status == 200 and "javascript" in headers["Content-Type"]
        js = body.decode("utf-8")
        assert "/api/login" in js and "/api/upload" in js
        assert "sessionStorage" not in js

        status, headers, body = _request(opener, f"{base}/fonts/inter-latin-var.woff2")
        assert status == 200 and headers["Content-Type"] == "font/woff2"
        assert body[:4] == b"wOF2"

        status, _, body = _request(opener, f"{base}/", method="HEAD")
        assert status == 200 and body == b""
        status, _, _ = _request(opener, f"{base}/favicon.ico")
        assert status == 204
    assert srv.status()["running"] is False
    assert isinstance(local_ip(), str) and local_ip()


def test_login_cookie_logout_and_rate_limit(server):
    srv, info = server
    base = f"http://127.0.0.1:{info['port']}"
    pin = info["pin"]
    wrong = "000000" if pin != "000000" else "111111"
    opener = _make_opener()

    status, _, payload, _ = _json_request(opener, f"{base}/api/me")
    assert status == 200 and payload == {"authenticated": False}
    for path in ("/api/files", "/api/chat", "/api/members"):
        status, _, payload, _ = _json_request(opener, f"{base}{path}")
        assert status == 401 and "Sesi berakhir" in payload["error"]
    status, _, body = _request(opener, f"{base}/download?name=a.txt")
    assert status == 401 and b"Sesi berakhir" in body
    status, _, payload, _ = _json_request(
        opener, f"{base}/api/upload?name=a.txt", method="POST"
    )
    assert status == 401 and "error" in payload

    # Login input validation.
    for body in (
        {"username": "", "pin": pin},
        {"username": "   ", "pin": pin},
        {"username": "x" * 41, "pin": pin},
        {"username": "A\nB", "pin": pin},
        {"username": "Andi", "pin": "123"},
        {"username": "Andi", "pin": "abcdef"},
        {"username": "Andi", "pin": 123456},
    ):
        status, _, payload, _ = _json_request(
            opener, f"{base}/api/login", body, method="POST"
        )
        assert status == 400 and "error" in payload

    status, _, payload, _ = _json_request(
        opener,
        f"{base}/api/login",
        {"username": "Andi", "pin": wrong},
        method="POST",
    )
    assert status == 403 and payload["error"] == "PIN salah."

    status, headers, payload, _ = _json_request(
        opener,
        f"{base}/api/login",
        {"username": "  Andi   Saputra  ", "pin": pin},
        method="POST",
    )
    assert status == 200 and payload["user"]["name"] == "Andi Saputra"
    set_cookie = headers.get("Set-Cookie", "")
    assert "nebeng_session=" in set_cookie
    assert "HttpOnly" in set_cookie and "SameSite=Strict" in set_cookie
    assert "Path=/" in set_cookie and f"Max-Age={nebeng_module.SESSION_TTL}" in set_cookie

    status, _, payload, _ = _json_request(opener, f"{base}/api/me")
    assert status == 200 and payload["authenticated"] is True
    assert payload["user"] == {"name": "Andi Saputra", "role": "guest"}
    status, _, payload, _ = _json_request(opener, f"{base}/api/files")
    assert status == 200 and payload == {"files": []}

    # Logout invalidates the session.
    status, headers, payload, _ = _json_request(
        opener, f"{base}/api/logout", {}, method="POST"
    )
    assert status == 200 and payload == {"ok": True}
    assert "Max-Age=0" in headers.get("Set-Cookie", "")
    status, _, payload, _ = _json_request(opener, f"{base}/api/me")
    assert status == 200 and payload == {"authenticated": False}
    status, _, payload, _ = _json_request(opener, f"{base}/api/files")
    assert status == 401

    # Invalid/stolen cookie token is rejected.
    bad_opener = _make_opener()
    status, _, _ = _request(
        bad_opener,
        f"{base}/api/files",
        headers={"Cookie": "nebeng_session=not-a-real-token"},
    )
    assert status == 401

    # Brute-force protection: 8 failed attempts allowed, the next one is 429.
    for _ in range(nebeng_module.LOGIN_MAX_FAILURES):
        status, _, payload, _ = _json_request(
            opener,
            f"{base}/api/login",
            {"username": "Budi", "pin": wrong},
            method="POST",
        )
        assert status == 403
    status, headers, payload, _ = _json_request(
        opener,
        f"{base}/api/login",
        {"username": "Budi", "pin": pin},
        method="POST",
    )
    assert status == 429
    assert "Terlalu banyak percobaan PIN" in payload["error"]
    assert int(headers.get("Retry-After", "0")) > 0


def test_upload_list_download_chat_and_members(server, tmp_path):
    srv, info = server
    base = f"http://127.0.0.1:{info['port']}"
    pin = info["pin"]
    share = srv.share_dir
    andi = _make_opener()
    budi = _make_opener()
    _login(andi, base, pin, "Andi")
    _login(budi, base, pin, "Budi")

    content = b"halo nebeng\nbaris dua"
    status, _, payload, _ = _upload(andi, base, "catatan.txt", content)
    assert status == 200
    assert payload == {"ok": True, "name": "catatan.txt", "size": len(content)}

    status, _, payload, _ = _upload(andi, base, "catatan.txt", content)
    assert status == 200 and payload["name"] == "catatan (1).txt"

    status, _, payload, _ = _upload(andi, base, "../../keluar.txt", b"aman")
    assert status == 200 and payload["name"] == "keluar.txt"
    assert (share / "keluar.txt").is_file()
    assert not (share.parent / "keluar.txt").exists()

    status, _, payload, _ = _upload(budi, base, "dari-budi.bin", b"abc")
    assert status == 200 and payload["name"] == "dari-budi.bin"

    status, _, payload, _ = _json_request(andi, f"{base}/api/files")
    assert status == 200
    files = {item["name"]: item for item in payload["files"]}
    assert set(files) == {"catatan.txt", "catatan (1).txt", "keluar.txt", "dari-budi.bin"}
    assert files["catatan.txt"]["size"] == len(content)
    assert files["catatan.txt"]["uploader"] == "Andi"
    assert isinstance(files["catatan.txt"]["at"], int) and files["catatan.txt"]["at"] > 0
    assert files["dari-budi.bin"]["uploader"] == "Budi"
    status = srv.status()
    assert {item["name"] for item in status["files"]} == set(files)

    # Symlinks are neither listed nor downloadable.
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("secret", encoding="utf-8")
    try:
        os.symlink(outside, share / "link.txt")
    except OSError:
        pass
    else:
        status, _, payload, _ = _json_request(andi, f"{base}/api/files")
        assert "link.txt" not in {item["name"] for item in payload["files"]}
        status, _, _ = _request(andi, f"{base}/download?name=link.txt")
        assert status == 404

    status, headers, body = _request(
        andi, f"{base}/download?name=catatan.txt"
    )
    assert status == 200 and body == content
    assert "attachment" in headers["Content-Disposition"]
    assert "catatan.txt" in headers["Content-Disposition"]

    status, _, _ = _request(andi, f"{base}/download?name=../keluar.txt")
    assert status in (400, 404)
    status, _, _ = _request(andi, f"{base}/download?name=tidak-ada.txt")
    assert status == 404

    # Chat uses the session username, not a client-supplied name.
    status, _, payload, _ = _json_request(
        andi,
        f"{base}/api/chat",
        {"name": "Palsu", "text": "Halo semua"},
        method="POST",
    )
    assert status == 200
    assert payload["message"]["id"] == 1
    assert payload["message"]["name"] == "Andi"
    assert payload["message"]["text"] == "Halo semua"
    assert isinstance(payload["message"]["at"], int)

    status, _, payload, _ = _json_request(
        budi, f"{base}/api/chat", {"text": "  Halo juga  "}, method="POST"
    )
    assert status == 200
    assert payload["message"]["name"] == "Budi"
    assert payload["message"]["text"] == "Halo juga"

    status, _, payload, _ = _json_request(andi, f"{base}/api/chat?after=1")
    assert status == 200 and [m["id"] for m in payload["messages"]] == [2]
    status, _, payload, _ = _json_request(andi, f"{base}/api/chat")
    assert status == 200 and [m["text"] for m in payload["messages"]] == ["Halo semua", "Halo juga"]

    status, _, payload, _ = _json_request(
        andi, f"{base}/api/chat", {"text": "   "}, method="POST"
    )
    assert status == 400 and "error" in payload
    status, _, payload, _ = _json_request(
        andi, f"{base}/api/chat", {"text": 123}, method="POST"
    )
    assert status == 400
    status, _, payload, _ = _json_request(
        andi, f"{base}/api/chat", {"text": "x" * 2001}, method="POST"
    )
    assert status == 400

    # Members list includes host + active logged-in users with self markers.
    status, _, payload, _ = _json_request(andi, f"{base}/api/members")
    assert status == 200
    members = payload["members"]
    assert [m["name"] for m in members] == ["Pemilik", "Andi", "Budi"]
    assert members[0] == {"name": "Pemilik", "role": "host", "self": False}
    assert members[1] == {"name": "Andi", "role": "guest", "self": True}
    assert members[2] == {"name": "Budi", "role": "guest", "self": False}
    status, _, payload, _ = _json_request(budi, f"{base}/api/members")
    budi_members = payload["members"]
    assert next(m for m in budi_members if m["name"] == "Budi")["self"] is True

    # Logout removes the member session from the list.
    _json_request(budi, f"{base}/api/logout", {}, method="POST")
    status, _, payload, _ = _json_request(andi, f"{base}/api/members")
    assert [m["name"] for m in payload["members"]] == ["Pemilik", "Andi"]


def test_host_username_maps_to_host_member(server):
    srv, info = server
    base = f"http://127.0.0.1:{info['port']}"
    opener = _make_opener()
    status, _, payload, _ = _json_request(
        opener, f"{base}/api/login", {"username": "pemilik", "pin": info["pin"]}, method="POST"
    )
    assert status == 200 and payload["user"]["role"] == "host"
    status, _, payload, _ = _json_request(opener, f"{base}/api/members")
    assert payload["members"] == [{"name": "Pemilik", "role": "host", "self": True}]


def test_upload_limits_and_chat_cap(server, monkeypatch):
    srv, info = server
    base = f"http://127.0.0.1:{info['port']}"
    opener = _make_opener()
    _login(opener, base, info["pin"], "Andi")

    monkeypatch.setattr(nebeng_module, "MAX_UPLOAD_BYTES", 4)
    status, _, payload, _ = _upload(opener, base, "besar.txt", b"12345")
    assert status == 413 and "error" in payload
    assert not (srv.share_dir / "besar.txt").exists()
    status, _, payload, _ = _upload(opener, base, "pas.txt", b"1234")
    assert status == 200 and payload["name"] == "pas.txt"
    status, _, payload, _ = _upload(opener, base, "", b"x")
    assert status == 400 and "error" in payload

    monkeypatch.setattr(nebeng_module, "MAX_CHAT_MESSAGES", 2)
    for text in ("satu", "dua", "tiga"):
        status, _, _, _ = _json_request(
            opener, f"{base}/api/chat", {"text": text}, method="POST"
        )
        assert status == 200
    status, _, payload, _ = _json_request(opener, f"{base}/api/chat")
    assert [m["text"] for m in payload["messages"]] == ["dua", "tiga"]
    assert [m["id"] for m in payload["messages"]] == [2, 3]


def test_stop_invalidates_sessions_and_new_start_new_pin(server):
    srv, info = server
    base = f"http://127.0.0.1:{info['port']}"
    opener = _make_opener()
    old_pin = info["pin"]
    _login(opener, base, old_pin, "Andi")
    srv.stop()
    new_info = srv.start()
    new_base = f"http://127.0.0.1:{new_info['port']}"
    assert len(new_info["pin"]) == 6 and new_info["pin"].isdigit()
    status, _, payload, _ = _json_request(opener, f"{new_base}/api/me")
    assert status == 200 and payload["authenticated"] is False
    wrong_pin = "000000" if new_info["pin"] != "000000" else "111111"
    status, _, payload, _ = _json_request(
        opener,
        f"{new_base}/api/login",
        {"username": "Andi", "pin": wrong_pin},
        method="POST",
    )
    assert status == 403
    _login(opener, new_base, new_info["pin"], "Andi")
    status, _, payload, _ = _json_request(opener, f"{new_base}/api/me")
    assert payload["authenticated"] is True
