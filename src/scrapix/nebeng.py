from __future__ import annotations

import json
import os
import re
import secrets
import socket
import tempfile
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

ASSET_DIR = Path(__file__).resolve().parent / "static" / "nebeng"
FONT_FILE = Path(__file__).resolve().parent / "static" / "fonts" / "inter-latin-var.woff2"

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_CHAT_MESSAGES = 200
MAX_CHAT_TEXT = 2000
MAX_CHAT_NAME = 40
MAX_FILENAME_LEN = 200
MAX_LOGIN_BODY = 8 * 1024
MAX_CHAT_BODY = 64 * 1024

SESSION_COOKIE = "nebeng_session"
SESSION_TTL = 12 * 3600
LOGIN_MAX_FAILURES = 8
LOGIN_WINDOW = 300
MEMBER_ACTIVE_SECONDS = 60

PAGE_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data: blob:; connect-src 'self'; font-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)

_INVALID_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_PIN_RE = re.compile(r"^[0-9]{6}$")


def local_ip() -> str:
    """Best-effort LAN IPv4 address for this machine."""
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("0."):
            return ip
    except OSError:
        pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip:
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def _sanitize_filename(name) -> str:
    if not isinstance(name, str):
        return ""
    name = name.replace("\\", "/").split("/")[-1]
    name = _INVALID_NAME_RE.sub("_", name).strip().strip(".")
    if not name or name in (".", ".."):
        return ""
    if len(name) > MAX_FILENAME_LEN:
        stem, dot, ext = name.rpartition(".")
        if dot and 1 <= len(ext) <= 10:
            keep = MAX_FILENAME_LEN - len(ext) - 1
            name = f"{stem[:keep]}.{ext}"
        else:
            name = name[:MAX_FILENAME_LEN]
        name = name.strip().strip(".")
    return name


def _clean_username(value) -> str:
    if not isinstance(value, str):
        raise ValueError("Username wajib diisi.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("Username mengandung karakter tidak valid.")
    name = " ".join(value.split())
    if not name:
        raise ValueError("Username wajib diisi.")
    if len(name) > MAX_CHAT_NAME:
        raise ValueError(f"Username maksimal {MAX_CHAT_NAME} karakter.")
    return name


def _asset_bytes(name: str) -> bytes:
    return (ASSET_DIR / name).read_bytes()


class NebengServer:
    """Local LAN file sharing and chat server."""

    def __init__(self, share_dir: Path):
        self.share_dir = Path(share_dir)
        self._lock = threading.RLock()
        self._file_lock = threading.RLock()
        self._chat_lock = threading.RLock()
        self._auth_lock = threading.RLock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._pin = ""
        self._port = 0
        self._url = ""
        self._running = False
        self._chat: list[dict] = []
        self._chat_seq = 0
        self._sessions: dict[str, dict] = {}
        self._login_failures: dict[str, list[float]] = {}
        self._file_meta: dict[str, dict] = {}

    @staticmethod
    def local_ip() -> str:
        return local_ip()

    def file_entries(self) -> list[dict]:
        files: list[dict] = []
        with self._file_lock:
            root = self.share_dir
            if not root.is_dir():
                return files
            try:
                entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                return files
            for entry in entries:
                try:
                    if entry.is_symlink() or not entry.is_file():
                        continue
                    st = entry.stat()
                except OSError:
                    continue
                meta = self._file_meta.get(entry.name, {})
                files.append({
                    "name": entry.name,
                    "size": int(st.st_size),
                    "uploader": str(meta.get("uploader") or ""),
                    "at": int(meta.get("at") or int(st.st_mtime * 1000)),
                })
        return files

    def commit_upload(self, tmp_path: Path, name: str, uploader: str) -> str:
        share = self.share_dir
        share.mkdir(parents=True, exist_ok=True)
        with self._file_lock:
            stored_name = name
            if (share / stored_name).exists():
                stem = Path(name).stem
                suffix = Path(name).suffix
                counter = 1
                while True:
                    candidate = f"{stem} ({counter}){suffix}"
                    if len(candidate) > MAX_FILENAME_LEN:
                        candidate = candidate[:MAX_FILENAME_LEN]
                    if not (share / candidate).exists():
                        stored_name = candidate
                        break
                    counter += 1
            os.replace(tmp_path, share / stored_name)
            self._file_meta[stored_name] = {
                "uploader": uploader,
                "at": int(time.time() * 1000),
            }
        return stored_name

    # ---- auth/session management ----

    def login_retry_after(self, ip: str) -> int:
        now = time.time()
        cutoff = now - LOGIN_WINDOW
        with self._auth_lock:
            failures = [
                stamp for stamp in self._login_failures.get(ip, [])
                if stamp > cutoff
            ]
            self._login_failures[ip] = failures
            if len(failures) >= LOGIN_MAX_FAILURES:
                return max(1, int(LOGIN_WINDOW - (now - failures[0])) + 1)
            return 0

    def record_login_failure(self, ip: str) -> None:
        now = time.time()
        cutoff = now - LOGIN_WINDOW
        with self._auth_lock:
            failures = [
                stamp for stamp in self._login_failures.get(ip, [])
                if stamp > cutoff
            ]
            failures.append(now)
            self._login_failures[ip] = failures[-50:]

    def clear_login_failures(self, ip: str) -> None:
        with self._auth_lock:
            self._login_failures.pop(ip, None)

    def _prune_sessions_unlocked(self, now: float) -> None:
        expired = [
            token for token, session in self._sessions.items()
            if now - session["last_seen"] > SESSION_TTL
        ]
        for token in expired:
            self._sessions.pop(token, None)

    def create_session(self, name: str) -> str:
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._auth_lock:
            self._prune_sessions_unlocked(now)
            self._sessions[token] = {
                "name": name,
                "created": now,
                "last_seen": now,
            }
        return token

    def auth_session(self, token: str) -> dict | None:
        if not token:
            return None
        now = time.time()
        with self._auth_lock:
            self._prune_sessions_unlocked(now)
            session = self._sessions.get(token)
            if session is None:
                return None
            session["last_seen"] = now
            return {
                "name": session["name"],
                "created": session["created"],
                "last_seen": now,
                "token": token,
            }

    def drop_session(self, token: str) -> None:
        if not token:
            return
        with self._auth_lock:
            self._sessions.pop(token, None)

    def members(self, token: str | None = None) -> list[dict]:
        now = time.time()
        with self._auth_lock:
            self._prune_sessions_unlocked(now)
            active = [
                (tok, session)
                for tok, session in self._sessions.items()
                if now - session["last_seen"] <= MEMBER_ACTIVE_SECONDS
            ]
            current = self._sessions.get(token) if token else None
            host_self = bool(
                current and current["name"].casefold() == "pemilik"
            )
            result = [{"name": "Pemilik", "role": "host", "self": host_self}]
            for tok, session in sorted(active, key=lambda item: item[1]["created"]):
                if session["name"].casefold() == "pemilik":
                    continue
                result.append({
                    "name": session["name"],
                    "role": "guest",
                    "self": tok == token,
                })
            return result

    def _status_unlocked(self) -> dict:
        return {
            "running": self._running,
            "port": self._port,
            "pin": self._pin,
            "url": self._url,
            "share_dir": str(self.share_dir),
            "files": self.file_entries(),
        }

    def start(self) -> dict:
        with self._lock:
            if self._running:
                status = self._status_unlocked()
                return {
                    "running": True,
                    "port": status["port"],
                    "pin": status["pin"],
                    "url": status["url"],
                }
            self.share_dir.mkdir(parents=True, exist_ok=True)
            owner = self

            class Handler(_NebengHandler):
                nebeng = owner

            try:
                server = ThreadingHTTPServer(("0.0.0.0", 0), Handler)
            except OSError as exc:
                raise RuntimeError(f"Tidak bisa memulai server Nebeng: {exc}") from exc
            server.daemon_threads = True
            pin = f"{secrets.randbelow(1000000):06d}"
            port = server.server_address[1]
            url = f"http://{local_ip()}:{port}"
            thread = threading.Thread(
                target=server.serve_forever,
                name="nebeng-http",
                daemon=True,
            )
            with self._chat_lock:
                self._chat = []
                self._chat_seq = 0
            with self._auth_lock:
                self._sessions.clear()
                self._login_failures.clear()
            self._server = server
            self._thread = thread
            self._pin = pin
            self._port = port
            self._url = url
            self._running = True
            try:
                thread.start()
            except Exception:
                self._server = None
                self._thread = None
                self._running = False
                self._pin = ""
                self._port = 0
                self._url = ""
                server.server_close()
                raise
            return {"running": True, "port": port, "pin": pin, "url": url}

    def stop(self) -> dict:
        with self._lock:
            server = self._server
            thread = self._thread
            self._running = False
            self._server = None
            self._thread = None
            self._pin = ""
            self._port = 0
            self._url = ""
        with self._auth_lock:
            self._sessions.clear()
            self._login_failures.clear()
        with self._chat_lock:
            self._chat = []
            self._chat_seq = 0
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
        return {"running": False}

    def status(self) -> dict:
        with self._lock:
            return self._status_unlocked()

    def __enter__(self) -> "NebengServer":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


class _NebengHandler(BaseHTTPRequestHandler):
    nebeng: NebengServer
    protocol_version = "HTTP/1.1"
    server_version = "Nebeng/2.0"

    def log_message(self, fmt, *args):  # keep test output quiet
        return

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: dict | None = None,
        head_only: bool = False,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        if not head_only and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_json(self, status: int, payload: dict, extra_headers: dict | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8", extra_headers=extra_headers)

    def _send_error_text(self, status: int, message: str) -> None:
        body = message.encode("utf-8")
        self._send_bytes(status, body, "text/plain; charset=utf-8")

    def _session_token(self) -> str:
        raw = self.headers.get("Cookie")
        if not raw:
            return ""
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except CookieError:
            return ""
        morsel = jar.get(SESSION_COOKIE)
        return morsel.value if morsel is not None else ""

    def _require_auth(self, json_error: bool = True) -> dict | None:
        session = self.nebeng.auth_session(self._session_token())
        if session is None:
            message = "Sesi berakhir. Silakan masuk lagi."
            if json_error:
                self._send_json(401, {"error": message})
            else:
                self._send_error_text(401, message)
            return None
        return session

    def _read_json_body(self, max_bytes: int) -> dict | None:
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else -1
        except ValueError:
            length = -1
        if length <= 0:
            self._send_json(400, {"error": "Body permintaan kosong atau tidak valid."})
            return None
        if length > max_bytes:
            self.close_connection = True
            self._send_json(413, {"error": "Permintaan terlalu besar."})
            return None
        try:
            raw = self.rfile.read(length)
        except OSError:
            return None
        if len(raw) != length:
            self._send_json(400, {"error": "Body permintaan tidak lengkap."})
            return None
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send_json(400, {"error": "JSON tidak valid."})
            return None
        if not isinstance(payload, dict):
            self._send_json(400, {"error": "JSON harus berupa objek."})
            return None
        return payload

    def _serve_asset(self, name: str, content_type: str) -> None:
        try:
            body = _asset_bytes(name)
        except OSError:
            self._send_error_text(404, "Aset tidak ditemukan.")
            return
        self._send_bytes(200, body, content_type)

    def do_GET(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=True)

        if path == "/":
            try:
                body = _asset_bytes("index.html")
            except OSError:
                self._send_error_text(500, "Halaman Nebeng tidak ditemukan.")
                return
            self._send_bytes(
                200,
                body,
                "text/html; charset=utf-8",
                extra_headers={"Content-Security-Policy": PAGE_CSP},
            )
            return

        if path == "/nebeng.css":
            self._serve_asset("nebeng.css", "text/css; charset=utf-8")
            return

        if path == "/nebeng.js":
            self._serve_asset("nebeng.js", "text/javascript; charset=utf-8")
            return

        if path == "/fonts/inter-latin-var.woff2":
            try:
                body = FONT_FILE.read_bytes()
            except OSError:
                self._send_error_text(404, "Font tidak ditemukan.")
                return
            self._send_bytes(200, body, "font/woff2")
            return

        if path == "/favicon.ico":
            self._send_bytes(204, b"", "image/x-icon")
            return

        if path == "/api/me":
            session = self.nebeng.auth_session(self._session_token())
            if session is None:
                self._send_json(200, {"authenticated": False})
            else:
                role = "host" if session["name"].casefold() == "pemilik" else "guest"
                self._send_json(200, {
                    "authenticated": True,
                    "user": {"name": session["name"], "role": role},
                })
            return

        if path == "/api/files":
            if self._require_auth(json_error=True) is None:
                return
            self._send_json(200, {"files": self.nebeng.file_entries()})
            return

        if path == "/download":
            if self._require_auth(json_error=False) is None:
                return
            self._handle_download(query)
            return

        if path == "/api/chat":
            if self._require_auth(json_error=True) is None:
                return
            after = 0
            try:
                after = int((query.get("after") or ["0"])[0])
            except ValueError:
                after = 0
            with self.nebeng._chat_lock:
                messages = [
                    dict(msg) for msg in self.nebeng._chat if msg["id"] > after
                ]
            self._send_json(200, {"messages": messages})
            return

        if path == "/api/members":
            session = self._require_auth(json_error=True)
            if session is None:
                return
            members = self.nebeng.members(session["token"])
            self._send_json(200, {"members": members})
            return

        if path.startswith("/api/"):
            if self._require_auth(json_error=True) is None:
                return
            self._send_json(404, {"error": "Endpoint tidak ditemukan."})
            return

        self._send_error_text(404, "Tidak ditemukan.")

    def do_HEAD(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/":
            try:
                body = _asset_bytes("index.html")
            except OSError:
                self._send_error_text(404, "Halaman Nebeng tidak ditemukan.")
                return
            self._send_bytes(
                200,
                body,
                "text/html; charset=utf-8",
                extra_headers={"Content-Security-Policy": PAGE_CSP},
                head_only=True,
            )
            return
        self._send_bytes(404, b"", "text/plain; charset=utf-8", head_only=True)

    def do_POST(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=True)

        if path == "/api/login":
            self._handle_login()
            return

        if path == "/api/logout":
            token = self._session_token()
            if token:
                self.nebeng.drop_session(token)
            cookie = f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
            self._send_json(200, {"ok": True}, {"Set-Cookie": cookie})
            return

        if path == "/api/upload":
            session = self._require_auth(json_error=True)
            if session is None:
                return
            self._handle_upload(query, session)
            return

        if path == "/api/chat":
            session = self._require_auth(json_error=True)
            if session is None:
                return
            self._handle_chat_post(session)
            return

        if path.startswith("/api/"):
            if self._require_auth(json_error=True) is None:
                return
        self._send_json(404, {"error": "Endpoint tidak ditemukan."})

    def _handle_login(self) -> None:
        payload = self._read_json_body(MAX_LOGIN_BODY)
        if payload is None:
            return
        try:
            name = _clean_username(payload.get("username"))
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        pin = payload.get("pin")
        if not isinstance(pin, str) or not _PIN_RE.fullmatch(pin):
            self._send_json(400, {"error": "PIN harus 6 digit angka."})
            return
        ip = self.client_address[0]
        retry_after = self.nebeng.login_retry_after(ip)
        if retry_after > 0:
            self._send_json(
                429,
                {"error": f"Terlalu banyak percobaan PIN. Coba lagi dalam {retry_after} detik."},
                {"Retry-After": str(retry_after)},
            )
            return
        expected = self.nebeng._pin
        if not expected or not secrets.compare_digest(pin, expected):
            self.nebeng.record_login_failure(ip)
            self._send_json(403, {"error": "PIN salah."})
            return
        self.nebeng.clear_login_failures(ip)
        token = self.nebeng.create_session(name)
        cookie = (
            f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; "
            f"Max-Age={SESSION_TTL}"
        )
        role = "host" if name.casefold() == "pemilik" else "guest"
        self._send_json(
            200,
            {"ok": True, "user": {"name": name, "role": role}},
            {"Set-Cookie": cookie},
        )

    def _handle_download(self, query: dict) -> None:
        raw_name = (query.get("name") or [""])[0]
        name = _sanitize_filename(raw_name)
        if not name or name != raw_name:
            self._send_error_text(400, "Nama file tidak valid.")
            return
        root = self.nebeng.share_dir.resolve()
        original = root / name
        target = original.resolve()
        if original.is_symlink() or target.parent != root or not target.is_file():
            self._send_error_text(404, "File tidak ditemukan.")
            return
        try:
            size = target.stat().st_size
            handle = target.open("rb")
        except OSError:
            self._send_error_text(404, "File tidak ditemukan.")
            return
        with handle:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header(
                "Content-Disposition",
                f"attachment; filename*=UTF-8''{quote(name)}",
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            while True:
                chunk = handle.read(64 * 1024)
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return

    def _handle_upload(self, query: dict, session: dict) -> None:
        raw_name = (query.get("name") or [""])[0]
        name = _sanitize_filename(raw_name)
        if not name:
            self._send_json(400, {"error": "Nama file tidak valid."})
            return
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else -1
        except ValueError:
            length = -1
        if length < 0:
            self._send_json(411, {"error": "Content-Length wajib ada."})
            return
        if length > MAX_UPLOAD_BYTES:
            self.close_connection = True
            max_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
            self._send_json(413, {"error": f"Ukuran file maksimal {max_mb} MB."})
            return
        share = self.nebeng.share_dir
        try:
            share.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(prefix=".upload-", suffix=".tmp", dir=share)
        except OSError:
            self._send_json(500, {"error": "Gagal menyimpan file."})
            return
        tmp = Path(tmp_path)
        try:
            with os.fdopen(fd, "wb") as handle:
                fd = -1
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(64 * 1024, remaining))
                    if not chunk:
                        raise OSError("Upload tidak lengkap.")
                    handle.write(chunk)
                    remaining -= len(chunk)
                handle.flush()
            stored_name = self.nebeng.commit_upload(tmp, name, session["name"])
            tmp = None
        except OSError:
            self._send_json(400, {"error": "Upload gagal atau tidak lengkap."})
            return
        except Exception:
            self._send_json(500, {"error": "Gagal menyimpan file."})
            return
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
        self._send_json(200, {"ok": True, "name": stored_name, "size": length})

    def _handle_chat_post(self, session: dict) -> None:
        payload = self._read_json_body(MAX_CHAT_BODY)
        if payload is None:
            return
        text = payload.get("text")
        if not isinstance(text, str):
            self._send_json(400, {"error": "Pesan harus berupa teks."})
            return
        text = text.strip()
        if not text:
            self._send_json(400, {"error": "Pesan tidak boleh kosong."})
            return
        if len(text) > MAX_CHAT_TEXT:
            self._send_json(400, {"error": f"Pesan maksimal {MAX_CHAT_TEXT} karakter."})
            return
        with self.nebeng._chat_lock:
            self.nebeng._chat_seq += 1
            message = {
                "id": self.nebeng._chat_seq,
                "name": session["name"],
                "text": text,
                "at": int(time.time() * 1000),
            }
            self.nebeng._chat.append(message)
            if len(self.nebeng._chat) > MAX_CHAT_MESSAGES:
                del self.nebeng._chat[: len(self.nebeng._chat) - MAX_CHAT_MESSAGES]
        self._send_json(200, {"ok": True, "message": message})
