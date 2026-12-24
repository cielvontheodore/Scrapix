from __future__ import annotations

import base64
import binascii
import json
import os
import re
import secrets
import socket
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_REQUEST_BYTES = 72 * 1024 * 1024
MAX_CHAT_MESSAGES = 200
MAX_CHAT_TEXT = 2000
MAX_CHAT_NAME = 40
MAX_FILENAME_LEN = 200

_INVALID_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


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


_PAGE_HTML = """<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Nebeng - Berbagi File &amp; Chat</title>
<style>
*{box-sizing:border-box}
body{margin:0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#052e16;color:#ecfdf5;min-height:100vh}
header{padding:16px;background:#064e3b;border-bottom:1px solid #065f46;display:flex;justify-content:space-between;align-items:center}
header h1{margin:0;font-size:20px;letter-spacing:.2px}
main{max-width:720px;margin:0 auto;padding:16px;display:grid;gap:16px}
.card{background:#064e3b;border:1px solid #065f46;border-radius:14px;padding:16px}
h2{margin:0 0 12px;font-size:16px;color:#a7f3d0}
input,button{font:inherit}
input[type=text],input[type=password]{width:100%;padding:12px;border-radius:10px;border:1px solid #047857;background:#022c22;color:#ecfdf5;outline:none}
input[type=text]:focus,input[type=password]:focus{border-color:#34d399}
button{padding:12px 16px;border:0;border-radius:10px;background:#10b981;color:#022c22;font-weight:700;cursor:pointer}
button:disabled{opacity:.6;cursor:wait}
button.secondary{background:#065f46;color:#d1fae5}
.row{display:flex;gap:8px;align-items:center}
.row > input{flex:1}
.hint{font-size:13px;color:#6ee7b7;margin-top:8px}
.error{color:#fecaca;background:#7f1d1d;padding:10px;border-radius:10px;margin-top:10px;display:none}
.hidden{display:none!important}
.file{display:flex;justify-content:space-between;gap:12px;align-items:center;padding:10px;border-bottom:1px solid #065f46}
.file:last-child{border-bottom:0}
.file a{color:#6ee7b7;text-decoration:none;word-break:break-all}
.file span{font-size:12px;color:#a7f3d0;white-space:nowrap}
.chat{display:flex;flex-direction:column;gap:8px;max-height:320px;overflow-y:auto;margin-bottom:12px}
.msg{background:#022c22;padding:10px;border-radius:10px}
.msg b{color:#34d399;font-size:13px}
.msg p{margin:4px 0 0;white-space:pre-wrap;word-break:break-word}
.msg small{color:#6ee7b7;font-size:11px}
.empty{color:#6ee7b7;font-size:14px}
</style>
</head>
<body>
<header>
<h1>Nebeng</h1>
<button class="secondary hidden" id="logoutBtn" type="button">Keluar</button>
</header>
<main>
<section class="card" id="loginCard">
<h2>Masuk dengan PIN</h2>
<form id="loginForm">
<div class="row">
<input id="pinInput" type="password" inputmode="numeric" maxlength="6" placeholder="6 digit PIN" autocomplete="off" required>
<button type="submit">Masuk</button>
</div>
</form>
<div class="error" id="loginError"></div>
<div class="hint">Minta PIN ke pemilik perangkat yang membagikan folder ini.</div>
</section>
<section id="app" class="hidden">
<div class="card">
<h2>Unggah File</h2>
<div class="row">
<input id="fileInput" type="file">
<button id="uploadBtn" type="button">Unggah</button>
</div>
<div class="hint" id="uploadStatus"></div>
</div>
<div class="card">
<h2>File Dibagikan</h2>
<div id="fileList"><div class="empty">Belum ada file.</div></div>
</div>
<div class="card">
<h2>Chat</h2>
<div class="chat" id="chatList"><div class="empty">Belum ada pesan.</div></div>
<form id="chatForm">
<div class="row" style="margin-bottom:8px">
<input id="chatName" type="text" maxlength="40" placeholder="Nama (opsional)">
</div>
<div class="row">
<input id="chatText" type="text" maxlength="2000" placeholder="Tulis pesan" required>
<button type="submit">Kirim</button>
</div>
</form>
</div>
</section>
</main>
<script>
(function(){
  var pin = sessionStorage.getItem('nebeng_pin') || '';
  var lastChatId = 0;
  var chatTimer = null;
  var loginCard = document.getElementById('loginCard');
  var app = document.getElementById('app');
  var logoutBtn = document.getElementById('logoutBtn');
  var loginError = document.getElementById('loginError');
  var fileList = document.getElementById('fileList');
  var chatList = document.getElementById('chatList');
  var uploadStatus = document.getElementById('uploadStatus');

  function apiUrl(path){
    var sep = path.indexOf('?') >= 0 ? '&' : '?';
    return path + sep + 'pin=' + encodeURIComponent(pin);
  }
  function formatSize(n){
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n/1024).toFixed(1) + ' KB';
    if (n < 1073741824) return (n/1048576).toFixed(1) + ' MB';
    return (n/1073741824).toFixed(1) + ' GB';
  }
  function showLogin(message){
    if (chatTimer) { clearInterval(chatTimer); chatTimer = null; }
    app.classList.add('hidden');
    logoutBtn.classList.add('hidden');
    loginCard.classList.remove('hidden');
    loginError.style.display = message ? 'block' : 'none';
    loginError.textContent = message || '';
  }
  function showApp(){
    loginCard.classList.add('hidden');
    loginError.style.display = 'none';
    app.classList.remove('hidden');
    logoutBtn.classList.remove('hidden');
    loadFiles();
    loadChat();
    if (chatTimer) clearInterval(chatTimer);
    chatTimer = setInterval(loadChat, 2000);
  }
  async function handleAuthError(res){
    if (res.status === 403) {
      sessionStorage.removeItem('nebeng_pin');
      pin = '';
      showLogin('PIN salah.');
      return true;
    }
    return false;
  }
  async function loadFiles(){
    try {
      var res = await fetch(apiUrl('/api/files'), {cache:'no-store'});
      if (await handleAuthError(res)) return;
      if (!res.ok) throw new Error('Gagal memuat file.');
      var data = await res.json();
      fileList.textContent = '';
      if (!data.files || !data.files.length) {
        var empty = document.createElement('div');
        empty.className = 'empty';
        empty.textContent = 'Belum ada file.';
        fileList.appendChild(empty);
        return;
      }
      data.files.forEach(function(f){
        var row = document.createElement('div');
        row.className = 'file';
        var link = document.createElement('a');
        link.href = apiUrl('/download') + '&name=' + encodeURIComponent(f.name);
        link.textContent = f.name;
        link.setAttribute('download', f.name);
        var size = document.createElement('span');
        size.textContent = formatSize(f.size);
        row.appendChild(link);
        row.appendChild(size);
        fileList.appendChild(row);
      });
    } catch (err) {
      uploadStatus.textContent = err.message || 'Terjadi kesalahan.';
    }
  }
  function appendMessage(msg){
    var item = document.createElement('div');
    item.className = 'msg';
    var who = document.createElement('b');
    who.textContent = msg.name || 'Tamu';
    var time = document.createElement('small');
    time.textContent = ' ' + new Date(msg.at).toLocaleTimeString('id-ID');
    var text = document.createElement('p');
    text.textContent = msg.text;
    item.appendChild(who);
    item.appendChild(time);
    item.appendChild(text);
    chatList.appendChild(item);
    chatList.scrollTop = chatList.scrollHeight;
  }
  async function loadChat(){
    if (!pin) return;
    try {
      var res = await fetch(apiUrl('/api/chat?after=' + lastChatId), {cache:'no-store'});
      if (await handleAuthError(res)) return;
      if (!res.ok) return;
      var data = await res.json();
      var messages = data.messages || [];
      if (messages.length) {
        var placeholder = chatList.querySelector('.empty');
        if (placeholder) placeholder.remove();
        messages.forEach(function(msg){
          if (msg.id > lastChatId) lastChatId = msg.id;
          appendMessage(msg);
        });
      }
    } catch (err) {}
  }
  document.getElementById('loginForm').addEventListener('submit', async function(ev){
    ev.preventDefault();
    var entered = document.getElementById('pinInput').value.trim();
    if (!entered) return;
    pin = entered;
    try {
      var res = await fetch(apiUrl('/api/files'), {cache:'no-store'});
      if (!res.ok) {
        pin = '';
        showLogin(res.status === 403 ? 'PIN salah.' : 'Gagal masuk.');
        return;
      }
      sessionStorage.setItem('nebeng_pin', pin);
      document.getElementById('pinInput').value = '';
      showApp();
    } catch (err) {
      pin = '';
      showLogin('Tidak bisa terhubung ke server.');
    }
  });
  logoutBtn.addEventListener('click', function(){
    sessionStorage.removeItem('nebeng_pin');
    pin = '';
    lastChatId = 0;
    fileList.textContent = '';
    chatList.textContent = '';
    showLogin('');
  });
  document.getElementById('uploadBtn').addEventListener('click', async function(){
    var input = document.getElementById('fileInput');
    var file = input.files && input.files[0];
    if (!file) { uploadStatus.textContent = 'Pilih file dulu.'; return; }
    var btn = document.getElementById('uploadBtn');
    if (file.size > 50 * 1024 * 1024) {
      uploadStatus.textContent = 'Ukuran file maksimal 50 MB.';
      return;
    }
    btn.disabled = true;
    uploadStatus.textContent = 'Mengunggah ' + file.name + '...';
    try {
      var dataUrl = await new Promise(function(resolve, reject){
        var reader = new FileReader();
        reader.onload = function(){ resolve(reader.result); };
        reader.onerror = function(){ reject(new Error('Gagal membaca file.')); };
        reader.readAsDataURL(file);
      });
      var res = await fetch(apiUrl('/api/upload'), {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({name: file.name, data: dataUrl})
      });
      if (await handleAuthError(res)) return;
      var data = await res.json().catch(function(){ return {}; });
      if (!res.ok) throw new Error(data.error || 'Gagal mengunggah file.');
      input.value = '';
      uploadStatus.textContent = 'Terunggah: ' + data.name;
      loadFiles();
    } catch (err) {
      uploadStatus.textContent = err.message || 'Gagal mengunggah file.';
    } finally {
      btn.disabled = false;
    }
  });
  document.getElementById('chatForm').addEventListener('submit', async function(ev){
    ev.preventDefault();
    var textInput = document.getElementById('chatText');
    var nameInput = document.getElementById('chatName');
    var text = textInput.value.trim();
    if (!text) return;
    try {
      var res = await fetch(apiUrl('/api/chat'), {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({name: nameInput.value.trim(), text: text})
      });
      if (await handleAuthError(res)) return;
      if (!res.ok) return;
      textInput.value = '';
      loadChat();
    } catch (err) {}
  });
  if (pin) { showApp(); } else { showLogin(''); }
})();
</script>
</body>
</html>
"""


class NebengServer:
    """Local LAN file sharing and chat server."""

    def __init__(self, share_dir: Path):
        self.share_dir = Path(share_dir)
        self._lock = threading.RLock()
        self._file_lock = threading.RLock()
        self._chat_lock = threading.RLock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._pin = ""
        self._port = 0
        self._url = ""
        self._running = False
        self._chat: list[dict] = []
        self._chat_seq = 0

    @staticmethod
    def local_ip() -> str:
        return local_ip()

    def _status_unlocked(self) -> dict:
        files: list[dict] = []
        if self.share_dir.is_dir():
            try:
                for entry in sorted(self.share_dir.iterdir(), key=lambda p: p.name):
                    try:
                        if entry.is_file():
                            files.append({"name": entry.name, "size": entry.stat().st_size})
                    except OSError:
                        continue
            except OSError:
                pass
        return {
            "running": self._running,
            "port": self._port,
            "pin": self._pin,
            "url": self._url,
            "share_dir": str(self.share_dir),
            "files": files,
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
    server_version = "Nebeng/1.0"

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

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_error_text(self, status: int, message: str) -> None:
        body = message.encode("utf-8")
        self._send_bytes(status, body, "text/plain; charset=utf-8")

    def _check_pin(self, query: dict, json_error: bool) -> bool:
        supplied = (query.get("pin") or [""])[0]
        expected = self.nebeng._pin
        if not expected or not secrets.compare_digest(supplied, expected):
            if json_error:
                self._send_json(403, {"error": "PIN salah."})
            else:
                self._send_error_text(403, "PIN salah.")
            return False
        return True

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

    def _list_files(self) -> list[dict]:
        root = self.nebeng.share_dir
        files: list[dict] = []
        if not root.is_dir():
            return files
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return files
        for entry in entries:
            try:
                if entry.is_file():
                    files.append({"name": entry.name, "size": entry.stat().st_size})
            except OSError:
                continue
        return files

    def do_GET(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=True)

        if path == "/":
            body = _PAGE_HTML.encode("utf-8")
            self._send_bytes(
                200,
                body,
                "text/html; charset=utf-8",
                extra_headers={
                    "Content-Security-Policy": (
                        "default-src 'self'; script-src 'unsafe-inline'; "
                        "style-src 'unsafe-inline'; img-src 'self' data: blob:; "
                        "connect-src 'self'; frame-ancestors 'none'"
                    )
                },
            )
            return

        if path == "/api/files":
            if not self._check_pin(query, json_error=True):
                return
            self._send_json(200, {"files": self._list_files()})
            return

        if path == "/download":
            if not self._check_pin(query, json_error=False):
                return
            self._handle_download(query)
            return

        if path == "/api/chat":
            if not self._check_pin(query, json_error=True):
                return
            after = 0
            try:
                after = int((query.get("after") or ["0"])[0])
            except ValueError:
                after = 0
            with self.nebeng._chat_lock:
                messages = [dict(msg) for msg in self.nebeng._chat if msg["id"] > after]
            self._send_json(200, {"messages": messages})
            return

        if path.startswith("/api/"):
            if not self._check_pin(query, json_error=True):
                return
            self._send_json(404, {"error": "Endpoint tidak ditemukan."})
            return

        self._send_error_text(404, "Tidak ditemukan.")

    def do_HEAD(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/":
            body = _PAGE_HTML.encode("utf-8")
            self._send_bytes(200, body, "text/html; charset=utf-8", head_only=True)
            return
        self._send_bytes(404, b"", "text/plain; charset=utf-8", head_only=True)

    def do_POST(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=True)

        if path == "/api/upload":
            if not self._check_pin(query, json_error=True):
                return
            self._handle_upload()
            return

        if path == "/api/chat":
            if not self._check_pin(query, json_error=True):
                return
            self._handle_chat_post()
            return

        if path.startswith("/api/"):
            if not self._check_pin(query, json_error=True):
                return
        self._send_json(404, {"error": "Endpoint tidak ditemukan."})

    def _handle_download(self, query: dict) -> None:
        raw_name = (query.get("name") or [""])[0]
        name = _sanitize_filename(raw_name)
        if not name or name != raw_name:
            self._send_error_text(400, "Nama file tidak valid.")
            return
        root = self.nebeng.share_dir.resolve()
        target = (root / name).resolve()
        if target.parent != root or not target.is_file():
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

    def _handle_upload(self) -> None:
        payload = self._read_json_body(MAX_REQUEST_BYTES)
        if payload is None:
            return
        raw_name = payload.get("name")
        name = _sanitize_filename(raw_name)
        if not name:
            self._send_json(400, {"error": "Nama file tidak valid."})
            return
        data = payload.get("data")
        if not isinstance(data, str):
            self._send_json(400, {"error": "Data file tidak valid."})
            return
        if data.startswith("data:") and "," in data:
            data = data.split(",", 1)[1]
        try:
            decoded = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            self._send_json(400, {"error": "Data base64 tidak valid."})
            return
        if len(decoded) > MAX_UPLOAD_BYTES:
            self._send_json(413, {"error": "Ukuran file maksimal 50 MB."})
            return

        share = self.nebeng.share_dir
        fd = None
        tmp_path = None
        try:
            with self.nebeng._file_lock:
                share.mkdir(parents=True, exist_ok=True)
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
                fd, tmp_path = tempfile.mkstemp(
                    prefix=f".{stored_name}.",
                    suffix=".tmp",
                    dir=share,
                )
                with os.fdopen(fd, "wb") as handle:
                    fd = None
                    handle.write(decoded)
                os.replace(tmp_path, share / stored_name)
                tmp_path = None
        except OSError:
            self._send_json(500, {"error": "Gagal menyimpan file."})
            return
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        self._send_json(
            200,
            {"ok": True, "name": stored_name, "size": len(decoded)},
        )

    def _handle_chat_post(self) -> None:
        payload = self._read_json_body(200 * 1024)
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
        raw_name = payload.get("name", "")
        if raw_name is None:
            raw_name = ""
        if not isinstance(raw_name, str):
            self._send_json(400, {"error": "Nama tidak valid."})
            return
        name = raw_name.strip()[:MAX_CHAT_NAME] or "Tamu"
        with self.nebeng._chat_lock:
            self.nebeng._chat_seq += 1
            message = {
                "id": self.nebeng._chat_seq,
                "name": name,
                "text": text,
                "at": int(time.time() * 1000),
            }
            self.nebeng._chat.append(message)
            if len(self.nebeng._chat) > MAX_CHAT_MESSAGES:
                del self.nebeng._chat[: len(self.nebeng._chat) - MAX_CHAT_MESSAGES]
        self._send_json(200, {"ok": True, "message": message})
