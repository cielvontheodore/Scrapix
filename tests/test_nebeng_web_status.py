import http.cookiejar
import json
import urllib.error
import urllib.request

import pytest

from scrapix.web import create_app


@pytest.fixture
def client(tmp_path):
    return create_app(
        tmp_path,
        allow_any_url=True,
        cookie_store=tmp_path / "store-cookies.txt",
        history_store=tmp_path / "history.json",
    ).test_client()


def _opener():
    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def _json_request(opener, url, payload, method="POST"):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with opener.open(req, timeout=5) as res:
            return res.status, json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_nebeng_status_members_start_and_stop(client):
    member = {"name": "Pemilik", "role": "host", "self": False}
    started = client.post("/api/nebeng/start", json={})
    assert started.status_code == 200
    try:
        started_data = started.get_json()
        assert started_data["running"] is True
        assert started_data["members"] == [member]

        status = client.get("/api/nebeng/status")
        assert status.status_code == 200
        data = status.get_json()
        assert data["running"] is True
        assert data["port"] == started_data["port"]
        assert data["pin"] == started_data["pin"]
        assert data["url"] == started_data["url"]
        assert data["share_dir"] == started_data["share_dir"]
        assert data["files"] == []
        assert "qr" in data
        assert isinstance(data["members"], list)
        assert member in data["members"]

        # Logged-in guest appears as an active member.
        base = f"http://127.0.0.1:{data['port']}"
        guest = _opener()
        code, _ = _json_request(
            guest,
            f"{base}/api/login",
            {"username": "Tamu", "pin": data["pin"]},
        )
        assert code == 200

        status = client.get("/api/nebeng/status").get_json()
        guest_entry = {"name": "Tamu", "role": "guest", "self": False}
        assert status["running"] is True
        assert member in status["members"]
        assert guest_entry in status["members"]
        assert len(status["members"]) == 2
    finally:
        stopped = client.post("/api/nebeng/stop", json={})
        assert stopped.status_code == 200
        stopped_data = stopped.get_json()
        assert stopped_data["running"] is False
        assert stopped_data["members"] == []

    status = client.get("/api/nebeng/status").get_json()
    assert status["running"] is False
    assert status["members"] == []
