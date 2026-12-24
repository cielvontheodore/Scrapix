import base64
import json
import urllib.error
import urllib.request

import pytest

import scrapix.nebeng as nebeng_module
from scrapix.nebeng import NebengServer, local_ip


def _request(url, data=None, headers=None, method=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, dict(res.headers), res.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def _json_request(url, payload=None, method=None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    status, resp_headers, body = _request(url, data=data, headers=headers, method=method)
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


def test_context_manager_and_local_ip(tmp_path):
    srv = NebengServer(tmp_path / "share")
    with srv as active:
        assert active is srv
        assert srv.status()["running"] is True
        port = srv.status()["port"]
        status, headers, body = _request(f"http://127.0.0.1:{port}/")
        assert status == 200
        assert "text/html" in headers["Content-Type"]
        html = body.decode("utf-8")
        assert "Nebeng" in html
        assert "Masuk dengan PIN" in html
        assert "/api/files" in html
        assert "sessionStorage" in html
        assert "cdn" not in html.lower()
    assert srv.status()["running"] is False
    assert isinstance(local_ip(), str) and local_ip()


def test_pin_required_on_api_and_download(server):
    srv, info = server
    base = f"http://127.0.0.1:{info['port']}"
    pin = info["pin"]
    wrong = "000000" if pin != "000000" else "111111"

    for path in ("/api/files", "/api/chat", "/download?name=a.txt"):
        status, _, _, _ = _json_request(f"{base}{path}")
        assert status == 403
        status, _, _, _ = _json_request(f"{base}{path}{'&' if '?' in path else '?'}pin={wrong}")
        assert status == 403

    status, _, _, _ = _json_request(f"{base}/api/upload?pin={wrong}", {"name": "a.txt", "data": "YQ=="})
    assert status == 403
    status, _, _, _ = _json_request(f"{base}/api/chat?pin={wrong}", {"text": "hai"})
    assert status == 403

    status, _, payload, _ = _json_request(f"{base}/api/files?pin={pin}")
    assert status == 200 and payload == {"files": []}
    status, _, payload, _ = _json_request(f"{base}/api/tidak-ada?pin={pin}")
    assert status == 404 and "error" in payload


def test_upload_list_download_chat_and_sanitizing(server):
    srv, info = server
    base = f"http://127.0.0.1:{info['port']}"
    pin = info["pin"]
    share = srv.share_dir

    content = b"halo nebeng\nbaris dua"
    b64 = base64.b64encode(content).decode("ascii")
    status, _, payload, _ = _json_request(
        f"{base}/api/upload?pin={pin}",
        {"name": "catatan.txt", "data": f"data:text/plain;base64,{b64}"},
    )
    assert status == 200
    assert payload == {"ok": True, "name": "catatan.txt", "size": len(content)}

    status, _, payload, _ = _json_request(
        f"{base}/api/upload?pin={pin}",
        {"name": "catatan.txt", "data": b64},
    )
    assert status == 200
    assert payload["name"] == "catatan (1).txt"

    status, _, payload, _ = _json_request(
        f"{base}/api/upload?pin={pin}",
        {"name": "../../keluar.txt", "data": base64.b64encode(b"aman").decode("ascii")},
    )
    assert status == 200
    assert payload["name"] == "keluar.txt"
    assert (share / "keluar.txt").is_file()
    assert not (share.parent / "keluar.txt").exists()

    status, _, payload, _ = _json_request(f"{base}/api/files?pin={pin}")
    assert status == 200
    files = {item["name"]: item["size"] for item in payload["files"]}
    assert files == {
        "catatan.txt": len(content),
        "catatan (1).txt": len(content),
        "keluar.txt": 4,
    }
    status = srv.status()
    assert status["running"] is True
    assert {item["name"] for item in status["files"]} == set(files)

    status, headers, body = _request(f"{base}/download?pin={pin}&name=catatan.txt")
    assert status == 200
    assert body == content
    assert "attachment" in headers["Content-Disposition"]
    assert "catatan.txt" in headers["Content-Disposition"]

    status, _, _ = _request(f"{base}/download?pin={pin}&name=../keluar.txt")
    assert status in (400, 404)
    status, _, _ = _request(f"{base}/download?pin={pin}&name=tidak-ada.txt")
    assert status == 404

    status, _, payload, _ = _json_request(
        f"{base}/api/chat?pin={pin}", {"name": "Budi", "text": "Halo semua"}
    )
    assert status == 200
    assert payload["message"]["id"] == 1
    assert payload["message"]["name"] == "Budi"
    assert payload["message"]["text"] == "Halo semua"
    assert isinstance(payload["message"]["at"], int)

    status, _, payload, _ = _json_request(f"{base}/api/chat?pin={pin}", {"text": "  Tanpa nama  "})
    assert status == 200
    assert payload["message"]["name"] == "Tamu"
    assert payload["message"]["text"] == "Tanpa nama"

    status, _, payload, _ = _json_request(f"{base}/api/chat?pin={pin}&after=1")
    assert status == 200
    assert [m["id"] for m in payload["messages"]] == [2]

    status, _, payload, _ = _json_request(f"{base}/api/chat?pin={pin}")
    assert status == 200
    assert [m["text"] for m in payload["messages"]] == ["Halo semua", "Tanpa nama"]

    status, _, payload, _ = _json_request(f"{base}/api/chat?pin={pin}", {"text": "   "})
    assert status == 400 and "error" in payload
    status, _, payload, _ = _json_request(f"{base}/api/chat?pin={pin}", {"text": 123})
    assert status == 400

    status, _, payload, _ = _json_request(
        f"{base}/api/upload?pin={pin}", {"name": "", "data": b64}
    )
    assert status == 400
    status, _, payload, _ = _json_request(
        f"{base}/api/upload?pin={pin}", {"name": "x.txt", "data": "!!!bukan base64!!!"}
    )
    assert status == 400
    status, _, payload, _ = _json_request(
        f"{base}/api/upload?pin={pin}", {"name": "x.txt", "data": 5}
    )
    assert status == 400


def test_upload_size_limit_and_chat_cap(server, monkeypatch):
    srv, info = server
    base = f"http://127.0.0.1:{info['port']}"
    pin = info["pin"]

    monkeypatch.setattr(nebeng_module, "MAX_UPLOAD_BYTES", 4)
    status, _, payload, _ = _json_request(
        f"{base}/api/upload?pin={pin}",
        {"name": "besar.txt", "data": base64.b64encode(b"12345").decode("ascii")},
    )
    assert status == 413 and "error" in payload
    assert not (srv.share_dir / "besar.txt").exists()

    monkeypatch.setattr(nebeng_module, "MAX_CHAT_MESSAGES", 2)
    for text in ("satu", "dua", "tiga"):
        status, _, _, _ = _json_request(f"{base}/api/chat?pin={pin}", {"text": text})
        assert status == 200
    status, _, payload, _ = _json_request(f"{base}/api/chat?pin={pin}")
    assert [m["text"] for m in payload["messages"]] == ["dua", "tiga"]
    assert [m["id"] for m in payload["messages"]] == [2, 3]
