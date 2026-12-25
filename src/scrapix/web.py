from __future__ import annotations

import argparse
import inspect
import json
import mimetypes
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

from . import __version__
from . import anime as anime_mod
from . import anime_alerts
from . import comic_base
from . import comic_download
from . import comic_komikcast
from . import comic_komikindo
from . import comic_shinigami
from . import converter as cv
from . import docx_edit
from . import downloader as dl
from . import file_tools
from . import fm_service
from . import nebeng
from . import music_store
from . import notes_store
from . import pdf_edit
from .cancel import JobCancelled
from .docx_store import DocxStore, DocxStoreError
from .pdf_store import MAX_PDF_BYTES, PdfStore, PdfStoreError
from .reading_store import ReadingStore, ReadingStoreError
from .sites import SITES, detect_site

STATIC = Path(__file__).parent / "static"
MAX_JOBS = 50
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
DEFAULT_OUTPUT = Path.home() / "Downloads" / "Scrapix"
UPDATE_RELEASE_API = "https://api.github.com/repos/cielvontheodore/Scrapix/releases/tags/android-latest"
UPDATE_APK_NAME = "Scrapix-android.apk"
DEFAULT_COOKIE_STORE = Path.home() / ".config" / "scrapix" / "cookies.txt"
MAX_COOKIE_BYTES = 512 * 1024
DEFAULT_HISTORY_STORE = Path.home() / ".config" / "scrapix" / "history.json"
DEFAULT_PDF_STORE = Path.home() / ".config" / "scrapix" / "pdfs"
MAX_HISTORY = 100
MAX_PDF_IMPORT_FILES = 50
COMIC_SOURCE_CONFIG = {
    "shinigami": {
        "label": comic_shinigami.PROVIDER_LABEL,
        "module": comic_shinigami,
        "headers": dict(comic_shinigami.IMAGE_HEADERS),
    },
    "komikindo": {
        "label": comic_komikindo.PROVIDER_LABEL,
        "module": comic_komikindo,
        "headers": dict(comic_komikindo.IMAGE_HEADERS),
    },
    "komikcast": {
        "label": comic_komikcast.PROVIDER_LABEL,
        "module": comic_komikcast,
        "headers": dict(comic_komikcast.IMAGE_HEADERS),
    },
}


def _mime_for(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


@dataclass
class Job:
    id: str
    status: str = "queued"  # queued | running | done | cancelled | error
    done: int = 0
    total: int | None = None
    message: str = ""
    files: list[Path] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def request_cancel(self) -> None:
        self.cancel_event.set()
        with self.lock:
            if self.status == "queued":
                self.status = "cancelled"
                self.message = "Dibatalkan"

    def log(self, message: str) -> None:
        text = str(message or "").strip()
        if not text:
            return
        with self.lock:
            self.logs.append(text[:500])
            if len(self.logs) > 200:
                self.logs = self.logs[-200:]

    def public(self) -> dict:
        with self.lock:
            status = self.status
            message = self.message
            logs = list(self.logs)
        return {
            "id": self.id,
            "status": status,
            "done": self.done,
            "total": self.total,
            "message": message,
            "logs": logs,
            "cancelling": self.is_cancelled() and status == "running",
            "files": [
                {
                    "name": p.name,
                    "size": p.stat().st_size if p.exists() else 0,
                    "mime": _mime_for(p),
                }
                for p in self.files
            ],
        }

    def finish(self, status: str, message: str = "") -> None:
        with self.lock:
            self.status = status
            self.message = message


def _accepts_cancel(fn) -> bool:
    try:
        return "cancel" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def _with_cancel(fn, *args, cancel=None, **kwargs):
    if cancel is not None and _accepts_cancel(fn):
        kwargs["cancel"] = cancel
    return fn(*args, **kwargs)


def _short(msg: str) -> str:
    msg = msg.replace("ERROR: ", "", 1).strip()
    return msg if len(msg) <= 300 else msg[:297] + "..."


def _history_matches_scope(entry: dict, scope: str) -> bool:
    kind = str(entry.get("kind", ""))
    if scope in ("", "all"):
        return True
    if scope == "downloader":
        return kind not in ("convert", "anime", "comic")
    if scope in ("convert", "anime", "comic"):
        return kind == scope
    return False


def _file_bytes(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _dir_stats(root: Path) -> tuple[int, int]:
    """Return (bytes, file_count) under root, ignoring missing paths/errors."""
    total = 0
    count = 0
    try:
        if not root.is_dir():
            return 0, 0
        for path in root.rglob("*"):
            try:
                if path.is_file():
                    total += path.stat().st_size
                    count += 1
            except OSError:
                continue
    except OSError:
        pass
    return total, count


def _safe_outdir_file(outdir: Path, rel) -> Path | None:
    if not isinstance(rel, str) or not rel:
        return None
    try:
        base = outdir.resolve()
        target = (base / rel).resolve()
        target.relative_to(base)
    except (ValueError, OSError):
        return None
    try:
        return target if target.is_file() else None
    except OSError:
        return None


def _int_or_none(value, lo: int, hi: int) -> int | None:
    if value in (None, "", 0, "0"):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        abort(400, "Nilai kualitas tidak valid")
    if not lo <= n <= hi:
        abort(400, "Nilai kualitas di luar batas")
    return n


def _commit_stage(stage: Path, outdir: Path, dest_subdir: str = "") -> list[Path]:
    moved: list[Path] = []
    if not stage.is_dir():
        return moved
    outdir.mkdir(parents=True, exist_ok=True)
    dest_base = (outdir / dest_subdir) if dest_subdir else outdir
    dest_base.mkdir(parents=True, exist_ok=True)
    for src in sorted(p for p in stage.rglob("*") if p.is_file()):
        rel = src.relative_to(stage)
        dest = dest_base / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            stem, suffix = dest.stem, dest.suffix
            n = 1
            while True:
                candidate = dest.with_name(f"{stem} ({n}){suffix}")
                if not candidate.exists():
                    dest = candidate
                    break
                n += 1
        shutil.move(str(src), str(dest))
        moved.append(dest)
    shutil.rmtree(stage, ignore_errors=True)
    return moved


def _drop_stage(stage: Path) -> None:
    try:
        if stage.is_dir():
            shutil.rmtree(stage, ignore_errors=True)
    except OSError:
        pass


def _begin_job(job: Job) -> bool:
    with job.lock:
        if job.cancel_event.is_set():
            job.status = "cancelled"
            job.message = "Dibatalkan"
            return False
        job.status = "running"
        return True


def _snapshot(root: Path) -> set[Path]:
    if not root.exists():
        return set()
    return {
        p for p in root.rglob("*")
        if p.is_file() and not any(part.startswith(".scrapix-") for part in p.relative_to(root).parts)
    }


def _looks_like_cookies(text: str) -> bool:
    if not text or "\x00" in text:
        return False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) == 7 and parts[0] and parts[5]:
            return True
    return False


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def create_app(
    outdir: Path,
    *,
    allow_any_url: bool = False,
    allowed_hosts: set[str] | None = None,
    cookies: str | Path | None = None,
    cookie_store: str | Path | None = None,
    history_store: str | Path | None = None,
    reading_store: str | Path | None = None,
    pdf_store: str | Path | None = None,
    pdf_inbox: str | Path | None = None,
    docx_store: str | Path | None = None,
    fm_roots: list[str] | None = None,
) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + 1024 * 1024
    jobs: dict[str, Job] = {}
    lock = threading.Lock()
    pool = ThreadPoolExecutor(max_workers=2)
    hls_tokens: dict[str, dict] = {}
    hls_lock = threading.Lock()
    anime_home_cache: dict = {"data": None, "at": 0.0}
    anime_home_lock = threading.Lock()
    comic_home_cache: dict[str, dict] = {}
    comic_home_lock = threading.Lock()
    comic_tokens: dict[str, dict] = {}
    comic_token_lock = threading.Lock()

    def register_comic_image(url: str, headers: dict | None = None) -> str:
        if (
            not isinstance(url, str)
            or not url.lower().startswith(("http://", "https://"))
            or len(url) > 4096
        ):
            raise ValueError("URL gambar komik tidak valid")
        token = secrets.token_urlsafe(18)
        now = time.time()
        with comic_token_lock:
            for key in [k for k, v in comic_tokens.items() if v["expires"] < now]:
                comic_tokens.pop(key, None)
            while len(comic_tokens) >= 10000:
                oldest = min(comic_tokens, key=lambda k: comic_tokens[k]["expires"])
                comic_tokens.pop(oldest, None)
            comic_tokens[token] = {
                "url": url,
                "headers": dict(headers or {}),
                "expires": now + 2 * 3600,
            }
        return token

    def register_hls(url: str, headers: dict | None, kind: str = "media") -> str:
        if (
            not isinstance(url, str)
            or not url.lower().startswith(("http://", "https://"))
            or len(url) > 4096
        ):
            raise ValueError("URL stream dari provider tidak valid")
        token = secrets.token_urlsafe(12)
        now = time.time()
        with hls_lock:
            for key in [k for k, v in hls_tokens.items() if v["expires"] < now]:
                hls_tokens.pop(key, None)
            while len(hls_tokens) >= 20000:
                oldest = min(hls_tokens, key=lambda k: hls_tokens[k]["expires"])
                hls_tokens.pop(oldest, None)
            hls_tokens[token] = {
                "url": url,
                "headers": dict(headers or {}),
                "kind": kind,
                "expires": now + 4 * 3600,
            }
        return token
    cookie_store_path = Path(cookie_store).expanduser() if cookie_store else DEFAULT_COOKIE_STORE
    history_path = Path(history_store).expanduser() if history_store else DEFAULT_HISTORY_STORE
    reading_path = (
        Path(reading_store).expanduser()
        if reading_store
        else history_path.parent / "reading.json"
    )
    reading = ReadingStore(reading_path)
    anime_alerts_store = anime_alerts.AnimeAlertsStore(
        history_path.parent / "anime_follows.json"
    )
    if pdf_store is None:
        if history_store is not None:
            pdf_store_path = Path(history_store).expanduser().parent / "pdfs"
        else:
            pdf_store_path = DEFAULT_PDF_STORE
    else:
        pdf_store_path = Path(pdf_store).expanduser()
    if pdf_inbox is None:
        pdf_inbox_path = pdf_store_path.parent / "pdf_inbox"
    else:
        pdf_inbox_path = Path(pdf_inbox).expanduser()
    pdf_library = PdfStore(pdf_store_path, pdf_inbox_path)
    docx_store_path = (
        Path(docx_store).expanduser()
        if docx_store is not None
        else pdf_store_path.parent / "docx"
    )
    docx_library = DocxStore(docx_store_path)
    tools_notes = notes_store.NotesStore(history_path.parent / "notes.json")
    tools_music = music_store.MusicStore(history_path.parent / "music.json")
    update_cache = {"at": 0.0, "data": None}
    update_cache_lock = threading.Lock()
    nebeng_server = nebeng.NebengServer(outdir / "Nebeng")
    file_manager = fm_service.FileManagerService(Path(outdir), fm_roots)
    history_lock = threading.Lock()
    cli_cookies = Path(cookies).expanduser() if cookies else None
    cookie_lock = threading.Lock()
    cookie_state = {
        "uploaded": cookie_store_path
        if cli_cookies is None and cookie_store_path.is_file()
        else None
    }

    def active_cookies() -> Path | None:
        with cookie_lock:
            return cookie_state["uploaded"] or cli_cookies

    def read_history() -> list[dict]:
        try:
            data = json.loads(history_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [e for e in data if isinstance(e, dict)]

    def write_history(entries: list[dict]) -> None:
        _write_private(history_path, json.dumps(entries, ensure_ascii=False, indent=2))

    def public_history_entry(e: dict) -> dict:
        files = []
        for f in e.get("files") or []:
            if isinstance(f, dict):
                files.append({
                    "name": str(f.get("name", "")),
                    "size": int(f.get("size", 0) or 0),
                    "mime": str(f.get("mime", "")),
                })
        return {
            "id": str(e.get("id", "")),
            "title": str(e.get("title", "")),
            "url": str(e.get("url", "")),
            "site": str(e.get("site", "")),
            "site_label": str(e.get("site_label", "")),
            "kind": str(e.get("kind", "")),
            "height": e.get("height") if isinstance(e.get("height"), int) else None,
            "abr": e.get("abr") if isinstance(e.get("abr"), int) else None,
            "thumbnail": str(e.get("thumbnail", "")),
            "created_at": int(e.get("created_at", 0) or 0),
            "show_id": str(e.get("show_id", "")),
            "episode": str(e.get("episode", "")),
            "show_title": str(e.get("show_title", "")),
            "files": files,
        }

    def record_history(
        job: Job, url: str, kind: str, height: int | None, abr: int | None,
        title: str, site_key: str, site_label: str, thumbnail: str = "",
        show_id: str = "", episode: str = "", show_title: str = "",
    ) -> None:
        if not job.files:
            return
        base = outdir.resolve()
        files = []
        for path in job.files:
            try:
                rel = path.resolve().relative_to(base).as_posix()
            except (ValueError, OSError):
                continue
            files.append({
                "name": path.name,
                "size": path.stat().st_size if path.exists() else 0,
                "mime": _mime_for(path),
                "path": rel,
            })
        if not files:
            return
        entry = {
            "id": job.id,
            "title": (title.strip() or files[0]["name"])[:200],
            "url": url,
            "site": site_key,
            "site_label": site_label,
            "kind": kind,
            "height": height,
            "abr": abr,
            "thumbnail": thumbnail[:2000],
            "created_at": int(time.time()),
            "files": files,
        }
        if show_id:
            entry["show_id"] = show_id[:80]
            entry["episode"] = str(episode)[:20]
            entry["show_title"] = (show_title or title)[:200]
        try:
            with history_lock:
                entries = read_history()
                entries.insert(0, entry)
                del entries[MAX_HISTORY:]
                write_history(entries)
        except OSError:
            # History is best-effort; never fail a finished download over it.
            pass

    @app.before_request
    def guard():
        # Block DNS-rebinding: only answer to our own host names.
        if allowed_hosts is not None and request.host not in allowed_hosts:
            abort(403, "Host tidak diizinkan")
        # JSON-only non-GET: a web page on another site cannot send this cross-origin.
        # Local uploads are multipart but require a custom header (CORS preflight).
        if request.method in ("POST", "PUT", "DELETE", "PATCH") and not request.is_json:
            upload = (
                request.headers.get("X-Scrapix-Request") == "1"
                and request.mimetype == "multipart/form-data"
                and request.path in (
                    "/api/convert", "/api/pdf/import", "/api/docx/import",
                    "/api/files/upload", "/api/fm/upload", "/api/tools/media",
                )
            )
            if not upload:
                abort(415, "Harus JSON")

    @app.errorhandler(HTTPException)
    def on_http_error(e: HTTPException):
        return jsonify(error=e.description or e.name), e.code

    # ---- static (served from root so the service worker can control "/") ----
    @app.get("/")
    def index():
        return send_from_directory(STATIC, "index.html")

    @app.get("/<path:name>")
    def static_root(name: str):
        resp = send_from_directory(STATIC, name)
        if name.endswith(".webmanifest"):
            resp.mimetype = "application/manifest+json"
        if name.endswith(".mjs"):
            resp.mimetype = "text/javascript"
        if name == "sw.js":
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    # ---- api ----
    @app.get("/api/config")
    def config():
        return jsonify(
            version=__version__,
            sites=[
                {"key": s.key, "label": s.label, "kinds": list(s.kinds), "hosts": list(s.hosts)}
                for s in SITES
            ],
            audio_bitrates=list(dl.AUDIO_BITRATES),
            video_audio_bitrates=list(dl.VIDEO_AUDIO_BITRATES),
            cookies=active_cookies() is not None,
            convert_ops=cv.public_operations(),
            anime_provider=anime_mod.PROVIDER_LABEL,
            comic_provider=" + ".join(
                config["label"] for config in COMIC_SOURCE_CONFIG.values()
            ),
            comic_sources=[
                {"id": source, "label": config["label"]}
                for source, config in COMIC_SOURCE_CONFIG.items()
            ],
        )

    @app.get("/api/update/check")
    def update_check():
        release = None
        now = time.time()
        force_refresh = request.args.get("refresh") == "1"
        with update_cache_lock:
            cached = update_cache["data"]
            if cached is not None and not force_refresh and now - update_cache["at"] < 300:
                release = dict(cached)
        if release is None:
            try:
                resp = requests.get(
                    UPDATE_RELEASE_API,
                    headers={
                        "Accept": "application/vnd.github+json",
                        "User-Agent": "Scrapix-UpdateChecker",
                    },
                    timeout=8,
                )
                if resp.status_code != 200:
                    return jsonify(error=f"GitHub API error HTTP {resp.status_code}"), 502
                raw = resp.json()
            except ValueError:
                return jsonify(error="Respon GitHub tidak valid."), 502
            except requests.RequestException as exc:
                return jsonify(error="Gagal cek update: " + _short(str(exc))), 502
            if not isinstance(raw, dict):
                return jsonify(error="Respon GitHub tidak valid."), 502
            body = str(raw.get("body") or "")
            commit_match = re.search(r"\b[0-9a-f]{40}\b", body, re.IGNORECASE)
            latest_commit = commit_match.group(0).lower() if commit_match else ""
            assets = raw.get("assets") if isinstance(raw.get("assets"), list) else []
            asset = next(
                (
                    item for item in assets
                    if isinstance(item, dict) and item.get("name") == UPDATE_APK_NAME
                ),
                None,
            )
            if not asset or not isinstance(asset.get("browser_download_url"), str):
                return jsonify(error="Asset APK tidak ditemukan di release terbaru."), 502
            release = {
                "latest_commit": latest_commit,
                "download_url": asset.get("browser_download_url") or "",
                "size": int(asset.get("size") or 0),
                "updated_at": str(asset.get("updated_at") or raw.get("published_at") or ""),
                "published_at": str(raw.get("published_at") or ""),
                "digest": str(asset.get("digest") or ""),
                "release_url": str(raw.get("html_url") or "https://github.com/cielvontheodore/Scrapix/releases/tag/android-latest"),
                "notes": body[:1200],
            }
            with update_cache_lock:
                update_cache["data"] = dict(release)
                update_cache["at"] = now
        current_commit = os.environ.get("SCRAPIX_BUILD_COMMIT", "").strip().lower()
        latest_commit = str(release.get("latest_commit") or "")
        update_available = bool(latest_commit) and (not current_commit or latest_commit != current_commit)
        payload = dict(release)
        payload.update({
            "current_version": __version__,
            "current_commit": current_commit,
            "update_available": update_available,
        })
        return jsonify(payload)

    # ---- reading history/prefs (server-side so it survives WebView origin changes) ----
    @app.get("/api/reading")
    def reading_state():
        return jsonify(reading.snapshot())

    @app.put("/api/reading/anime")
    def reading_put_anime():
        data = request.get_json(silent=True)
        history = data.get("history") if isinstance(data, dict) else None
        try:
            saved = reading.set_anime_history(history)
        except ReadingStoreError as exc:
            abort(400, str(exc))
        return jsonify(ok=True, history=saved)

    @app.put("/api/reading/comic")
    def reading_put_comic():
        data = request.get_json(silent=True)
        history = data.get("history") if isinstance(data, dict) else None
        try:
            saved = reading.set_comic_history(history)
        except ReadingStoreError as exc:
            abort(400, str(exc))
        return jsonify(ok=True, history=saved)

    @app.put("/api/reading/prefs")
    def reading_put_prefs():
        data = request.get_json(silent=True)
        try:
            prefs = reading.update_prefs(data)
        except ReadingStoreError as exc:
            abort(400, str(exc))
        return jsonify(ok=True, prefs=prefs)

    @app.delete("/api/reading/anime")
    def reading_clear_anime():
        removed = reading.clear_anime_history()
        return jsonify(ok=True, removed=removed)

    @app.delete("/api/reading/comic")
    def reading_clear_comic():
        removed = reading.clear_comic_history()
        return jsonify(ok=True, removed=removed)

    @app.post("/api/cookies")
    def upload_cookies():
        data = request.get_json(silent=True)
        text = data.get("cookies") if isinstance(data, dict) else None
        if not isinstance(text, str) or not text.strip():
            abort(400, "Data cookies kosong")
        if len(text.encode("utf-8")) > MAX_COOKIE_BYTES:
            abort(400, "File cookies terlalu besar (maks 512 KB)")
        if not _looks_like_cookies(text):
            abort(400, "Format cookies tidak valid (harus Netscape cookies.txt)")
        try:
            _write_private(cookie_store_path, text)
        except OSError:
            abort(500, "Gagal menyimpan cookies")
        with cookie_lock:
            cookie_state["uploaded"] = cookie_store_path
        return jsonify(ok=True, cookies=True)

    @app.delete("/api/cookies")
    def clear_cookies():
        with cookie_lock:
            uploaded = cookie_state["uploaded"]
            cookie_state["uploaded"] = None
        if uploaded is not None and uploaded == cookie_store_path:
            same_as_cli = (
                cli_cookies is not None
                and cookie_store_path.resolve() == cli_cookies.resolve()
            )
            if not same_as_cli:
                try:
                    cookie_store_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    abort(500, "Gagal menghapus cookies")
        return jsonify(ok=True, cookies=active_cookies() is not None)

    def clean_url(data) -> str:
        url = str((data or {}).get("url", "")).strip()
        if not url.startswith(("http://", "https://")):
            abort(400, "Link harus diawali http:// atau https://")
        if not allow_any_url and detect_site(url) is None:
            abort(400, "Situs belum didukung")
        return url

    @app.post("/api/probe")
    def probe():
        data = request.get_json(silent=True)
        url = clean_url(data)
        site = detect_site(url)
        info = None
        try:
            extra_args = (data or {}).get("extra_args", "")
            if extra_args:
                info = dl.probe(url, cookies=active_cookies(), extra_args=extra_args)
            else:
                info = dl.probe(url, cookies=active_cookies())
        except dl.DownloadFailed as e:
            if site is not None and site.key == "tiktok":
                try:
                    info = dl.probe_photo(url, cookies=active_cookies())
                except Exception:
                    info = None
            if info is None:
                return jsonify(error=_short(str(e))), 422
        return jsonify(
            title=info.title,
            uploader=info.uploader,
            duration=info.duration,
            heights=info.heights,
            thumbnail=info.thumbnail,
            photo_count=info.photo_count,
        )

    def _job_stage(job_id: str) -> Path:
        return outdir / f".scrapix-job-{job_id}"

    def run_job(
        job: Job, url: str, kind: str, height: int | None, abr: int | None,
        title: str = "", thumbnail: str = "", extra_args: str = "",
        dest_subdir: str = "",
    ) -> None:
        if not _begin_job(job):
            return
        cookie = active_cookies()
        site = detect_site(url)
        site_key = site.key if site else ""
        site_label = site.label if site else "Situs"
        stage = _job_stage(job.id)
        cancel = job.is_cancelled
        job.log(f"Mulai {kind}: {url}")

        def on_progress(done: int, total: int | None) -> None:
            job.done, job.total = done, total

        try:
            stage.mkdir(parents=True, exist_ok=True)
            if cancel():
                raise JobCancelled()
            if kind == "slideshow":
                _with_cancel(
                    dl.download_slideshow, url, stage, cookies=cookie, cancel=cancel
                )
            elif kind == "image":
                # Hold the same lock as gallery-dl so two image jobs don't stomp
                # on gallery-dl's global config.
                with dl.GALLERY_LOCK:
                    code = _with_cancel(
                        dl.download_images, url, stage, cookies=cookie, cancel=cancel
                    )
                    if cancel():
                        raise JobCancelled()
                    new = sorted(p for p in stage.rglob("*") if p.is_file())
                if not new:
                    prefix = f"gallery-dl gagal (kode {code}). " if code != 0 else ""
                    raise dl.DownloadFailed(
                        f"{prefix}Tidak ada gambar yang terunduh. Konten ini mungkin butuh "
                        "login/cookies, atau link ini bukan post gambar."
                    )
            else:
                media_kwargs = dict(
                    kind=kind, height=height, abr=abr,
                    on_progress=on_progress, cookies=cookie,
                )
                if extra_args:
                    media_kwargs["extra_args"] = extra_args
                _with_cancel(
                    dl.download_media,
                    url, stage, cancel=cancel, **media_kwargs,
                )
            if cancel():
                raise JobCancelled()
            files = _commit_stage(stage, outdir, dest_subdir)
            job.files = files
            job.log("Selesai: " + (", ".join(p.name for p in files) or "tanpa file"))
            record_history(
                job, url, kind, height, abr, title, site_key, site_label, thumbnail
            )
            job.finish("done")
        except JobCancelled:
            _drop_stage(stage)
            job.files = []
            job.log("Dibatalkan")
            job.finish("cancelled", "Dibatalkan")
        except (dl.DownloadFailed, ValueError) as e:
            _drop_stage(stage)
            job.files = []
            job.log("Gagal: " + str(e))
            job.finish("error", _short(str(e)))
        except Exception as e:  # keep the server alive whatever happens
            _drop_stage(stage)
            job.files = []
            job.log("Error tak terduga: " + str(e))
            job.finish("error", f"Error tak terduga: {e}")

    @app.post("/api/download")
    def start():
        data = request.get_json(silent=True) or {}
        url = clean_url(data)
        kind = data.get("kind")
        if kind not in ("video", "audio", "image", "slideshow"):
            abort(400, "Jenis download tidak valid")
        height = _int_or_none(data.get("height"), 100, 4320)
        abr = _int_or_none(data.get("abr"), 32, 512)
        raw_title = data.get("title")
        title = raw_title.strip()[:200] if isinstance(raw_title, str) else ""
        extra_args = data.get("extra_args", "")
        try:
            dl.parse_extra_args(extra_args)
        except dl.DownloadFailed as exc:
            abort(400, str(exc))
        raw_thumb = data.get("thumbnail")
        thumbnail = (
            raw_thumb.strip()[:2000]
            if isinstance(raw_thumb, str)
            and raw_thumb.strip().startswith(("http://", "https://"))
            else ""
        )
        job = Job(id=uuid.uuid4().hex[:12])
        with lock:
            jobs[job.id] = job
            while len(jobs) > MAX_JOBS:  # drop the oldest finished job
                old = next((k for k, j in jobs.items() if j.status in ("done", "error", "cancelled")), None)
                if old is None:
                    break
                del jobs[old]
        pool.submit(run_job, job, url, kind, height, abr, title, thumbnail, extra_args)
        return jsonify(id=job.id), 202

    @app.post("/api/playlist")
    def playlist_expand():
        data = request.get_json(silent=True) or {}
        url = clean_url(data)
        try:
            items = dl.list_playlist(url, cookies=active_cookies())
        except dl.DownloadFailed as exc:
            return jsonify(error=_short(str(exc))), 422
        return jsonify(items=items)

    def run_convert_job(
        job: Job, op_id: str, files: list[Path], workdir: Path, title: str
    ) -> None:
        if not _begin_job(job):
            shutil.rmtree(workdir, ignore_errors=True)
            return
        stage = _job_stage(job.id)
        cancel = job.is_cancelled
        try:
            stage.mkdir(parents=True, exist_ok=True)
            if cancel():
                raise JobCancelled()
            outputs = _with_cancel(
                cv.convert, op_id, files, stage, cancel=cancel
            )
            if cancel():
                raise JobCancelled()
            if not outputs:
                raise cv.ConversionError("Tidak ada file hasil konversi.")
            moved = _commit_stage(stage, outdir)
            if not moved:
                raise cv.ConversionError("Tidak ada file hasil konversi.")
            job.files = moved
            record_history(job, "", "convert", None, None, title, "", "Konverter", "")
            job.finish("done")
        except JobCancelled:
            _drop_stage(stage)
            job.files = []
            job.finish("cancelled", "Dibatalkan")
        except cv.ConversionError as e:
            _drop_stage(stage)
            job.files = []
            job.finish("error", _short(str(e)))
        except Exception as e:
            _drop_stage(stage)
            job.files = []
            job.finish("error", _short(f"Error tak terduga: {e}"))
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    @app.post("/api/convert")
    def convert_file():
        if (
            request.headers.get("X-Scrapix-Request") != "1"
            or request.mimetype != "multipart/form-data"
        ):
            abort(415, "Permintaan konversi tidak valid")
        op_id = (request.form.get("op") or "").strip()
        op = next((o for o in cv.public_operations() if o["id"] == op_id), None)
        if op is None:
            abort(400, "Operasi konversi tidak dikenal")
        uploads = [f for f in request.files.getlist("files") if f and f.filename]
        if not uploads:
            abort(400, "Pilih file dulu")
        if len(uploads) < op["min_files"]:
            abort(400, f"Operasi ini butuh minimal {op['min_files']} file")
        if not op["multiple"] and len(uploads) > 1:
            abort(400, "Operasi ini hanya menerima satu file")
        if request.content_length and request.content_length > MAX_UPLOAD_BYTES:
            abort(413, "File terlalu besar (maks 200 MB)")
        names: list[str] = []
        for upload in uploads:
            original = Path(str(upload.filename).replace("\\", "/")).name
            ext = Path(original).suffix.lower().lstrip(".")
            if ext not in op["input"]:
                abort(400, f"Tipe file .{ext or '?'} tidak didukung untuk {op['label']}.")
            names.append(original or "file")
        outdir.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix=".scrapix-upload-", dir=outdir))
        saved: list[Path] = []
        try:
            for idx, (upload, original) in enumerate(zip(uploads, names)):
                safe_name = f"{idx}-{Path(original).name}"
                target = workdir / safe_name
                upload.save(str(target))
                saved.append(target)
        except Exception:
            shutil.rmtree(workdir, ignore_errors=True)
            abort(400, "Gagal menyimpan file upload")
        title = f"{op['label']} · {names[0]}"[:200]
        job = Job(id=uuid.uuid4().hex[:12])
        with lock:
            jobs[job.id] = job
            while len(jobs) > MAX_JOBS:
                old = next((k for k, j in jobs.items() if j.status in ("done", "error", "cancelled")), None)
                if old is None:
                    break
                del jobs[old]
        pool.submit(run_convert_job, job, op_id, saved, workdir, title)
        return jsonify(id=job.id), 202

    # ---- anime (ported from ani-cli 5.2.4 / Miruro) ----
    def run_anime_job(
        job: Job, show: str, ep: str, mode: str, title: str, local_base: str,
        show_title: str = "", thumbnail: str = "",
    ) -> None:
        if not _begin_job(job):
            return
        stage = _job_stage(job.id)
        cancel = job.is_cancelled
        try:
            if cancel():
                raise JobCancelled()
            stream = anime_mod.resolve_stream(show, ep, mode)
            if cancel():
                raise JobCancelled()
            try:
                token = register_hls(stream["url"], stream.get("headers"))
            except ValueError as e:
                raise anime_mod.AnimeError(str(e))
            # The bundled Android FFmpeg has no TLS/HTTPS protocol, so ffmpeg reads
            # the HLS playlist/segments from our local tokenized HTTP proxy.
            local_stream = dict(stream)
            local_stream["url"] = f"{local_base}/api/anime/hls/{token}"
            local_stream["headers"] = {}
            stage.mkdir(parents=True, exist_ok=True)
            _with_cancel(
                anime_mod.download_episode, local_stream, stage, title, cancel=cancel
            )
            if cancel():
                raise JobCancelled()
            moved = _commit_stage(stage, outdir)
            if not moved:
                raise anime_mod.AnimeError("Tidak ada file episode yang dihasilkan.")
            job.files = moved
            record_history(
                job, "", "anime", None, None, title, "", "Anime",
                thumbnail=thumbnail, show_id=show, episode=ep,
                show_title=show_title or title,
            )
            job.finish("done")
        except JobCancelled:
            _drop_stage(stage)
            job.files = []
            job.finish("cancelled", "Dibatalkan")
        except anime_mod.AnimeError as e:
            _drop_stage(stage)
            job.files = []
            job.finish("error", _short(str(e)))
        except Exception as e:
            _drop_stage(stage)
            job.files = []
            job.finish("error", _short(f"Error tak terduga: {e}"))

    def run_comic_job(
        job: Job, source: str, chapter_id: str, title: str, thumbnail: str = ""
    ) -> None:
        if not _begin_job(job):
            return
        stage = _job_stage(job.id)
        cancel = job.is_cancelled
        config = COMIC_SOURCE_CONFIG.get(source)

        def on_progress(done: int, total: int | None) -> None:
            job.done, job.total = done, total

        try:
            if config is None:
                raise comic_base.ComicError("Sumber komik tidak valid.")
            stage.mkdir(parents=True, exist_ok=True)
            filename = comic_download.safe_pdf_name(title)
            _with_cancel(
                comic_download.download_chapter_pdf,
                config["module"], chapter_id, stage, filename,
                cancel=cancel, on_progress=on_progress,
            )
            if cancel():
                raise JobCancelled()
            moved = _commit_stage(stage, outdir)
            if not moved:
                raise comic_base.ComicError("PDF komik tidak dihasilkan.")
            job.files = moved
            record_history(
                job, "", "comic", None, None, title, source, "Komik",
                thumbnail=thumbnail,
            )
            job.finish("done")
        except JobCancelled:
            _drop_stage(stage)
            job.files = []
            job.finish("cancelled", "Dibatalkan")
        except (comic_base.ComicError, comic_download.ComicDownloadError) as e:
            _drop_stage(stage)
            job.files = []
            job.finish("error", _short(str(e)))
        except Exception as e:
            _drop_stage(stage)
            job.files = []
            job.finish("error", _short(f"Error tak terduga: {e}"))

    @app.get("/api/anime/search")
    def anime_search():
        query = (request.args.get("q") or "").strip()[:100]
        if not query:
            abort(400, "Kata kunci kosong")
        try:
            results = anime_mod.search(query)
        except anime_mod.AnimeError as e:
            return jsonify(error=_short(str(e))), 502
        return jsonify(results=results)

    @app.get("/api/anime/home")
    def anime_home():
        force = request.args.get("refresh") == "1"
        if not force:
            with anime_home_lock:
                cached = anime_home_cache["data"]
                if cached and time.time() - anime_home_cache["at"] < 600:
                    return jsonify(cached)
        try:
            data = anime_mod.home()
        except anime_mod.AnimeError as e:
            with anime_home_lock:
                cached = anime_home_cache["data"]
            if cached:
                return jsonify({**cached, "stale": True})
            return jsonify(error=_short(str(e))), 502
        with anime_home_lock:
            anime_home_cache["data"] = data
            anime_home_cache["at"] = time.time()
        return jsonify({**data, "stale": False})

    @app.get("/api/anime/episodes")
    def anime_episodes():
        show = (request.args.get("show") or "").strip()
        try:
            episodes = anime_mod.episodes(show)
        except anime_mod.AnimeError as e:
            status = 400 if "tidak valid" in str(e).lower() else 502
            return jsonify(error=_short(str(e))), status
        return jsonify(episodes=episodes)

    @app.get("/api/anime/follows")
    def anime_follows():
        return jsonify(anime_alerts_store.snapshot())

    @app.post("/api/anime/follows")
    def anime_follow_add():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            abort(400, "Data anime tidak valid")
        try:
            saved = anime_alerts_store.add_follow(data)
        except anime_alerts.AnimeAlertsError as exc:
            abort(400, str(exc))
        return jsonify(
            ok=True,
            follow=saved,
            follows=anime_alerts_store.follows(),
        )

    @app.delete("/api/anime/follows/<show_id>")
    def anime_follow_remove(show_id: str):
        if not anime_alerts.is_valid_show_id(show_id):
            abort(400, "ID anime tidak valid")
        if not anime_alerts_store.remove_follow(show_id):
            abort(404, "Anime tidak diikuti")
        return jsonify(
            ok=True,
            removed=True,
            follows=anime_alerts_store.follows(),
        )

    @app.post("/api/anime/follows/<show_id>/seen")
    def anime_follow_seen(show_id: str):
        try:
            follow = anime_alerts_store.mark_seen(show_id)
        except anime_alerts.AnimeAlertsError as exc:
            abort(404, str(exc))
        return jsonify(
            ok=True,
            follow=follow,
            follows=anime_alerts_store.follows(),
        )

    @app.post("/api/anime/updates/check")
    def anime_updates_check():
        data = request.get_json(silent=True)
        raw_force = data.get("force") if isinstance(data, dict) else None
        force = request.args.get("force", "").strip().lower() in ("1", "true", "yes")
        if not force and raw_force is not None:
            if isinstance(raw_force, bool):
                force = raw_force
            elif isinstance(raw_force, (int, float)):
                force = raw_force != 0
            elif isinstance(raw_force, str):
                force = raw_force.strip().lower() in ("1", "true", "yes")
        result = anime_alerts_store.check(force)
        return jsonify(result)

    @app.post("/api/anime/play")
    def anime_play():
        data = request.get_json(silent=True) or {}
        show = str(data.get("show", "")).strip()
        ep = str(data.get("episode", "")).strip()
        mode = str(data.get("mode", "sub")).strip().lower()
        if not show or not ep:
            abort(400, "Pilih anime dan episode dulu")
        if mode not in ("sub", "dub"):
            mode = "sub"
        try:
            stream = anime_mod.resolve_stream(show, ep, mode)
        except anime_mod.AnimeError as e:
            status = 400 if "tidak valid" in str(e).lower() else 502
            return jsonify(error=_short(str(e))), status
        try:
            token = register_hls(stream["url"], stream.get("headers"))
        except ValueError as e:
            return jsonify(error=str(e)), 502
        subtitles = []
        for sub in stream.get("subtitles") or []:
            try:
                sub_token = register_hls(
                    sub.get("url"), stream.get("headers"), kind="subtitle"
                )
            except (ValueError, AttributeError):
                continue
            subtitles.append({
                "url": f"/api/anime/hls/{sub_token}",
                "label": str(sub.get("label") or "Subtitle")[:80],
                "language": str(sub.get("language") or "en")[:16],
            })
            if len(subtitles) >= 20:
                break
        return jsonify(
            url=f"/api/anime/hls/{token}",
            track=stream["track"],
            server=stream["server"],
            subtitles=subtitles,
        )

    @app.post("/api/anime/download")
    def anime_download():
        data = request.get_json(silent=True) or {}
        show = str(data.get("show", "")).strip()
        ep = str(data.get("episode", "")).strip()
        mode = str(data.get("mode", "sub")).strip().lower()
        if not show or not ep:
            abort(400, "Pilih anime dan episode dulu")
        if mode not in ("sub", "dub"):
            mode = "sub"
        raw_title = data.get("title")
        title = raw_title.strip()[:150] if isinstance(raw_title, str) and raw_title.strip() else f"Anime E{ep}"
        raw_show_title = data.get("show_title") or data.get("showTitle")
        show_title = (
            raw_show_title.strip()[:200]
            if isinstance(raw_show_title, str) and raw_show_title.strip()
            else title
        )
        raw_thumb = data.get("thumbnail")
        thumbnail = (
            raw_thumb.strip()[:2000]
            if isinstance(raw_thumb, str)
            and raw_thumb.strip().startswith(("http://", "https://"))
            else ""
        )
        local_base = request.host_url.rstrip("/")
        job = Job(id=uuid.uuid4().hex[:12])
        with lock:
            jobs[job.id] = job
            while len(jobs) > MAX_JOBS:
                old = next((k for k, j in jobs.items() if j.status in ("done", "error", "cancelled")), None)
                if old is None:
                    break
                del jobs[old]
        pool.submit(
            run_anime_job, job, show, ep, mode, title, local_base,
            show_title, thumbnail,
        )
        return jsonify(id=job.id), 202

    @app.get("/api/anime/hls/<token>")
    def anime_hls(token: str):
        with hls_lock:
            entry = hls_tokens.get(token)
        if not entry or entry["expires"] < time.time():
            abort(404, "Stream tidak ditemukan atau sudah kedaluwarsa")
        headers = {"User-Agent": anime_mod.UA}
        headers.update(entry["headers"])
        if entry.get("kind") == "subtitle":
            try:
                upstream = requests.get(entry["url"], headers=headers, timeout=(10, 30))
            except requests.RequestException as e:
                abort(502, f"CDN subtitle error: {_short(str(e))}")
            if upstream.status_code >= 400:
                code = upstream.status_code
                upstream.close()
                abort(502, f"CDN subtitle HTTP {code}")
            raw_bytes = upstream.content
            upstream.close()
            if len(raw_bytes) > 4 * 1024 * 1024:
                abort(502, "File subtitle terlalu besar")
            vtt = anime_mod.subtitle_as_vtt(raw_bytes.decode("utf-8", errors="replace"))
            if not vtt:
                abort(502, "Format subtitle tidak didukung")
            resp = Response(vtt)
            resp.headers["Content-Type"] = "text/vtt; charset=utf-8"
            resp.headers["Cache-Control"] = "no-store"
            return resp
        range_header = request.headers.get("Range")
        if range_header:
            headers["Range"] = range_header
        try:
            upstream = requests.get(
                entry["url"], headers=headers, stream=True, timeout=(10, 30)
            )
        except requests.RequestException as e:
            abort(502, f"CDN stream error: {_short(str(e))}")
        if upstream.status_code >= 400:
            code = upstream.status_code
            upstream.close()
            abort(502, f"CDN stream HTTP {code}")
        ctype = upstream.headers.get("Content-Type", "")
        looks_m3u8 = (
            "mpegurl" in ctype.lower()
            or entry["url"].split("?", 1)[0].lower().endswith(".m3u8")
        )
        if looks_m3u8:
            text = upstream.text
            upstream.close()
            base = upstream.url or entry["url"]
            lines: list[str] = []
            for raw_line in text.replace("\r\n", "\n").split("\n"):
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith("#"):
                    if 'URI="' in line:
                        def repl(match, _base=base, _entry=entry):
                            target = urljoin(_base, match.group(1))
                            tok = register_hls(target, _entry["headers"])
                            return f'URI="/api/anime/hls/{tok}"'
                        line = re.sub(r'URI="([^"]+)"', repl, line)
                    lines.append(line)
                else:
                    target = urljoin(base, line)
                    tok = register_hls(target, entry["headers"])
                    lines.append(f"/api/anime/hls/{tok}")
            resp = Response("\n".join(lines) + "\n")
            resp.headers["Content-Type"] = "application/vnd.apple.mpegurl"
            resp.headers["Cache-Control"] = "no-store"
            return resp

        def generate():
            try:
                for chunk in upstream.iter_content(chunk_size=65536):
                    if chunk:
                        yield chunk
            finally:
                upstream.close()

        resp = Response(generate(), status=upstream.status_code)
        for header in (
            "Content-Type", "Content-Length", "Content-Range",
            "Accept-Ranges", "Cache-Control",
        ):
            if header in upstream.headers:
                resp.headers[header] = upstream.headers[header]
        return resp

    def get_job(job_id: str) -> Job:
        job = jobs.get(job_id)
        if job is None:
            abort(404, "Job tidak ditemukan")
        return job

    @app.get("/api/jobs/<job_id>")
    def job_status(job_id: str):
        return jsonify(get_job(job_id).public())

    @app.post("/api/jobs/<job_id>/cancel")
    def job_cancel(job_id: str):
        job = get_job(job_id)
        job.request_cancel()
        return jsonify(job.public()), 202

    @app.get("/api/jobs/<job_id>/files/<int:index>")
    def job_file(job_id: str, index: int):
        job = get_job(job_id)
        if not 0 <= index < len(job.files) or not job.files[index].exists():
            abort(404, "File tidak ada")
        return send_file(job.files[index], as_attachment=True)

    # ---- comics (Shinigami + KomikIndo + KomikCast) ----
    def comic_provider():
        source = (request.args.get("source") or "shinigami").strip().lower()
        config = COMIC_SOURCE_CONFIG.get(source)
        if config is None:
            abort(400, "Sumber komik tidak valid")
        return source, config

    def comic_error_status(exc: Exception) -> int:
        msg = str(exc).lower()
        if "tidak ditemukan" in msg:
            return 404
        if any(
            part in msg
            for part in (
                "tidak valid", "tidak didukung", "belum ada chapter",
                "kosong", "tidak punya gambar",
            )
        ):
            return 400
        return 502

    def localize_comic_item(item: dict, source: str) -> dict:
        result = dict(item)
        headers = dict(COMIC_SOURCE_CONFIG[source]["headers"])
        for field in ("cover", "cover_small"):
            url = result.get(field)
            if isinstance(url, str) and url.startswith(("http://", "https://")):
                try:
                    token = register_comic_image(url, headers)
                    result[field] = f"/api/comic/image/{token}"
                except ValueError:
                    result[field] = ""
        return result

    def localize_comic_home(data: dict, source: str) -> dict:
        result = dict(data)
        result["spotlight"] = [
            localize_comic_item(item, source)
            for item in data.get("spotlight") or []
            if isinstance(item, dict)
        ]
        sections = []
        for section in data.get("sections") or []:
            if not isinstance(section, dict):
                continue
            copy = dict(section)
            copy["items"] = [
                localize_comic_item(item, source)
                for item in section.get("items") or []
                if isinstance(item, dict)
            ]
            sections.append(copy)
        result["sections"] = sections
        result["source"] = source
        return result

    @app.get("/api/comic/home")
    def comic_home():
        source, config = comic_provider()
        provider = config["module"]
        force = request.args.get("refresh") == "1"
        if not force:
            with comic_home_lock:
                cached = comic_home_cache.get(source)
                if cached and time.time() - cached["at"] < 600:
                    return jsonify(localize_comic_home(cached["data"], source))
        try:
            data = provider.home()
        except comic_base.ComicError as exc:
            with comic_home_lock:
                cached = comic_home_cache.get(source)
            if cached:
                return jsonify({**localize_comic_home(cached["data"], source), "stale": True})
            return jsonify(error=_short(str(exc))), 502
        with comic_home_lock:
            comic_home_cache[source] = {"data": data, "at": time.time()}
        return jsonify({**localize_comic_home(data, source), "stale": False})

    @app.get("/api/comic/search")
    def comic_search():
        source, config = comic_provider()
        provider = config["module"]
        query = (request.args.get("q") or "").strip()[:100]
        kind = (request.args.get("kind") or "").strip().lower()
        if kind and kind not in config["module"].KINDS:
            abort(400, "Kategori komik tidak valid")
        try:
            results = provider.search(query, kind)
        except comic_base.ComicError as exc:
            return jsonify(error=_short(str(exc))), comic_error_status(exc)
        return jsonify(results=[
            localize_comic_item(item, source)
            for item in results
            if isinstance(item, dict)
        ])

    @app.get("/api/comic/detail/<manga_id>")
    def comic_detail(manga_id: str):
        source, config = comic_provider()
        try:
            data = config["module"].detail(manga_id)
        except comic_base.ComicError as exc:
            return jsonify(error=_short(str(exc))), comic_error_status(exc)
        return jsonify(comic=localize_comic_item(data, source))

    @app.get("/api/comic/chapters/<manga_id>")
    def comic_chapters(manga_id: str):
        source, config = comic_provider()
        lang = (request.args.get("lang") or "").strip().lower()
        try:
            data = config["module"].chapters(manga_id, lang)
        except comic_base.ComicError as exc:
            return jsonify(error=_short(str(exc))), comic_error_status(exc)
        return jsonify(data)

    @app.get("/api/comic/chapter/<chapter_id>")
    def comic_chapter(chapter_id: str):
        source, config = comic_provider()
        try:
            data = config["module"].chapter_pages(chapter_id)
        except comic_base.ComicError as exc:
            return jsonify(error=_short(str(exc))), comic_error_status(exc)
        pages = []
        try:
            for url in data.get("pages") or []:
                token = register_comic_image(url, data.get("headers"))
                pages.append({"url": f"/api/comic/image/{token}"})
        except ValueError as exc:
            return jsonify(error=str(exc)), 502
        return jsonify(
            chapter_id=data.get("chapter_id", chapter_id),
            pages=pages,
            total=len(pages),
        )

    @app.post("/api/comic/download")
    def comic_download_start():
        data = request.get_json(silent=True) or {}
        source = str(data.get("source") or "shinigami").strip().lower()
        if source not in COMIC_SOURCE_CONFIG:
            abort(400, "Sumber komik tidak valid")
        chapter_id = str(data.get("chapter_id") or "").strip()
        if not chapter_id or len(chapter_id) > 240:
            abort(400, "Pilih chapter dulu")
        raw_title = data.get("title")
        title = raw_title.strip()[:180] if isinstance(raw_title, str) and raw_title.strip() else "Komik"
        raw_thumb = data.get("thumbnail")
        thumbnail = (
            raw_thumb.strip()[:2000]
            if isinstance(raw_thumb, str)
            and raw_thumb.strip().startswith(("http://", "https://"))
            else ""
        )
        job = Job(id=uuid.uuid4().hex[:12])
        with lock:
            jobs[job.id] = job
            while len(jobs) > MAX_JOBS:
                old = next(
                    (k for k, j in jobs.items() if j.status in ("done", "error", "cancelled")),
                    None,
                )
                if old is None:
                    break
                del jobs[old]
        pool.submit(run_comic_job, job, source, chapter_id, title, thumbnail)
        return jsonify(id=job.id), 202

    @app.get("/api/comic/image/<token>")
    def comic_image(token: str):
        with comic_token_lock:
            entry = comic_tokens.get(token)
        if not entry or entry["expires"] < time.time():
            abort(404, "Gambar tidak ditemukan atau sudah kedaluwarsa")
        headers = {"User-Agent": comic_base.UA}
        headers.update(entry.get("headers") or {})
        try:
            upstream = requests.get(
                entry["url"], headers=headers, stream=True, timeout=(10, 30)
            )
        except requests.RequestException as exc:
            abort(502, f"CDN gambar error: {_short(str(exc))}")
        if upstream.status_code >= 400:
            code = upstream.status_code
            upstream.close()
            abort(502, f"CDN gambar HTTP {code}")

        def generate():
            try:
                for chunk in upstream.iter_content(chunk_size=65536):
                    if chunk:
                        yield chunk
            finally:
                upstream.close()

        resp = Response(generate(), status=upstream.status_code)
        for header in ("Content-Type", "Content-Length"):
            if header in upstream.headers:
                resp.headers[header] = upstream.headers[header]
        resp.headers.setdefault("Content-Type", "image/jpeg")
        resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    # ---- local PDF library (used by PDF viewer + Android open-with) ----
    @app.get("/api/pdf/list")
    def pdf_list():
        return jsonify(files=pdf_library.list())

    @app.post("/api/pdf/import")
    def pdf_import():
        uploads = request.files.getlist("files")
        if not uploads:
            uploads = request.files.getlist("file")
        if not uploads:
            abort(400, "Pilih file PDF dulu")
        imported: list[dict] = []
        errors: list[str] = []
        for upload in uploads[:MAX_PDF_IMPORT_FILES]:
            filename = upload.filename or "document.pdf"
            data = upload.stream.read(MAX_PDF_BYTES + 1)
            try:
                imported.append(pdf_library.import_bytes(filename, data))
            except PdfStoreError as exc:
                errors.append(f"{filename}: {exc}")
            except OSError:
                errors.append(f"{filename}: gagal menyimpan file")
        if not imported:
            abort(400, errors[0] if errors else "Tidak ada PDF yang diimpor")
        return jsonify(files=imported, errors=errors)

    @app.post("/api/pdf/new")
    def pdf_new():
        from fpdf import FPDF

        data = request.get_json(silent=True) or {}
        raw_name = data.get("name")
        name = (
            str(raw_name).strip()[:160]
            if isinstance(raw_name, str) and raw_name.strip()
            else "Dokumen Baru.pdf"
        )
        if not name.lower().endswith(".pdf"):
            name += ".pdf"
        size_key = str(data.get("size") or "a4").strip().lower()
        orientation = str(data.get("orientation") or "portrait").strip().lower()
        if size_key not in ("a4", "letter"):
            abort(400, "Ukuran halaman tidak valid")
        if orientation not in ("portrait", "landscape"):
            abort(400, "Orientasi halaman tidak valid")
        width, height = (595.28, 841.89) if size_key == "a4" else (612.0, 792.0)
        if orientation == "landscape":
            width, height = height, width
        try:
            pdf = FPDF(unit="pt", format=(width, height))
            pdf.set_auto_page_break(False)
            pdf.add_page()
            raw = bytes(pdf.output())
            entry = pdf_library.import_bytes(name, raw)
        except PdfStoreError as exc:
            abort(400, str(exc))
        except Exception as exc:
            abort(500, f"Gagal membuat PDF baru: {exc}")
        return jsonify(ok=True, file=entry)

    @app.post("/api/pdf/sync-inbox")
    def pdf_sync_inbox():
        try:
            imported, errors = pdf_library.sync_inbox()
        except OSError:
            abort(500, "Gagal membaca inbox PDF")
        if not imported and errors:
            return jsonify(error=errors[0], errors=errors, files=[]), 400
        return jsonify(files=imported, errors=errors)

    @app.get("/api/pdf/file/<entry_id>")
    def pdf_file(entry_id: str):
        path = pdf_library.file_path(entry_id)
        if path is None:
            abort(404, "PDF tidak ditemukan")
        entry = pdf_library.get(entry_id) or {}
        resp = send_file(
            path,
            mimetype="application/pdf",
            as_attachment=False,
            download_name=entry.get("name", "document.pdf"),
            conditional=True,
        )
        resp.headers["Cache-Control"] = "private, max-age=600"
        return resp

    @app.get("/api/pdf/history")
    def pdf_history():
        return jsonify(files=pdf_library.history())

    @app.post("/api/pdf/<entry_id>/progress")
    def pdf_progress(entry_id: str):
        data = request.get_json(silent=True) or {}
        try:
            entry = pdf_library.mark_viewed(entry_id, data.get("page"))
        except PdfStoreError as exc:
            abort(500, str(exc))
        if entry is None:
            abort(404, "PDF tidak ditemukan")
        return jsonify(ok=True, file=entry)

    @app.get("/api/pdf/thumb/<entry_id>")
    def pdf_thumb_get(entry_id: str):
        path = pdf_library.thumb_path(entry_id)
        if path is None:
            abort(404, "Preview tidak ada")
        resp = send_file(path, mimetype="image/jpeg")
        resp.headers["Cache-Control"] = "private, max-age=86400"
        return resp

    @app.post("/api/pdf/thumb/<entry_id>")
    def pdf_thumb_put(entry_id: str):
        data = request.get_json(silent=True) or {}
        try:
            entry = pdf_library.save_thumb(entry_id, data.get("data", ""))
        except PdfStoreError as exc:
            abort(400, str(exc))
        except OSError:
            abort(500, "Gagal menyimpan preview")
        if entry is None:
            abort(404, "PDF tidak ditemukan")
        return jsonify(ok=True, file=entry)

    @app.get("/api/pdf/<entry_id>/annotations")
    def pdf_annotations_get(entry_id: str):
        entry = pdf_library.get(entry_id)
        if entry is None:
            abort(404, "PDF tidak ditemukan")
        sidecar = pdf_library.load_sidecar(entry_id)
        try:
            normalized = pdf_edit.normalize_sidecar(sidecar, page_count=entry["pages"] or None)
        except pdf_edit.PdfEditError:
            normalized = pdf_edit.empty_sidecar()
        return jsonify(ok=True, sidecar=normalized, has_edits=pdf_edit.sidecar_has_edits(normalized))

    @app.put("/api/pdf/<entry_id>/annotations")
    def pdf_annotations_put(entry_id: str):
        entry = pdf_library.get(entry_id)
        if entry is None:
            abort(404, "PDF tidak ditemukan")
        data = request.get_json(silent=True) or {}
        try:
            normalized = pdf_edit.normalize_sidecar(
                data.get("sidecar", data), page_count=entry["pages"] or None
            )
            pdf_library.save_sidecar(entry_id, normalized)
        except pdf_edit.PdfEditError as exc:
            abort(400, str(exc))
        except PdfStoreError as exc:
            abort(400, str(exc))
        return jsonify(ok=True, sidecar=normalized, has_edits=pdf_edit.sidecar_has_edits(normalized))

    @app.delete("/api/pdf/<entry_id>/annotations")
    def pdf_annotations_delete(entry_id: str):
        if pdf_library.get(entry_id) is None:
            abort(404, "PDF tidak ditemukan")
        pdf_library.clear_sidecar(entry_id)
        return jsonify(ok=True, sidecar=pdf_edit.empty_sidecar(), has_edits=False)

    @app.post("/api/pdf/<entry_id>/save")
    def pdf_save_edit(entry_id: str):
        entry = pdf_library.get(entry_id)
        path = pdf_library.file_path(entry_id)
        if entry is None or path is None:
            abort(404, "PDF tidak ditemukan")
        data = request.get_json(silent=True) or {}
        mode = str(data.get("mode") or "copy").strip().lower()
        if mode not in ("copy", "overwrite"):
            abort(400, "Mode simpan tidak valid")
        sidecar = data.get("sidecar", pdf_library.load_sidecar(entry_id))
        try:
            normalized = pdf_edit.normalize_sidecar(sidecar, page_count=entry["pages"] or None)
            output = pdf_edit.flatten_pdf(path.read_bytes(), normalized)
        except pdf_edit.PdfEditError as exc:
            abort(400, str(exc))
        except OSError:
            abort(500, "Gagal membaca PDF")
        if mode == "overwrite":
            try:
                updated = pdf_library.replace_bytes(entry_id, output)
            except PdfStoreError as exc:
                abort(400, str(exc))
            if updated is None:
                abort(404, "PDF tidak ditemukan")
            return jsonify(ok=True, mode=mode, file=updated)
        raw_name = data.get("name")
        name = (
            str(raw_name).strip()[:180]
            if isinstance(raw_name, str) and raw_name.strip()
            else (Path(entry["name"]).stem + " (edit).pdf")
        )
        try:
            created = pdf_library.import_bytes(name, output)
        except PdfStoreError as exc:
            abort(400, str(exc))
        return jsonify(ok=True, mode=mode, file=created)

    @app.delete("/api/pdf")
    def pdf_clear_all():
        before = _dir_stats(pdf_store_path)[0] + _dir_stats(pdf_inbox_path)[0]
        try:
            removed = pdf_library.clear_all()
        except OSError:
            abort(500, "Gagal menghapus PDF")
        after = _dir_stats(pdf_store_path)[0] + _dir_stats(pdf_inbox_path)[0]
        return jsonify(ok=True, removed=removed, freed=max(0, before - after))

    @app.delete("/api/pdf/<entry_id>")
    def pdf_delete(entry_id: str):
        if not pdf_library.delete(entry_id):
            abort(404, "PDF tidak ditemukan")
        return jsonify(ok=True)

    # ---- local DOCX library + editor ----
    @app.get("/api/docx/list")
    def docx_list():
        return jsonify(files=docx_library.list())

    @app.post("/api/docx/new")
    def docx_new():
        data = request.get_json(silent=True) or {}
        raw_name = data.get("name")
        name = (
            str(raw_name).strip()[:160]
            if isinstance(raw_name, str) and raw_name.strip()
            else "Dokumen Baru.docx"
        )
        if not name.lower().endswith(".docx"):
            name += ".docx"
        try:
            raw = docx_edit.new_docx()
            entry = docx_library.import_bytes(name, raw)
        except DocxStoreError as exc:
            abort(400, str(exc))
        except Exception as exc:
            abort(500, f"Gagal membuat DOCX baru: {exc}")
        return jsonify(ok=True, file=entry)

    @app.post("/api/docx/import")
    def docx_import():
        uploads = request.files.getlist("files")
        if not uploads:
            uploads = request.files.getlist("file")
        if not uploads:
            abort(400, "Pilih file DOCX dulu")
        imported: list[dict] = []
        errors: list[str] = []
        for upload in uploads[:MAX_PDF_IMPORT_FILES]:
            filename = upload.filename or "document.docx"
            data = upload.stream.read(MAX_PDF_BYTES + 1)
            try:
                imported.append(docx_library.import_bytes(filename, data))
            except DocxStoreError as exc:
                errors.append(f"{filename}: {exc}")
            except OSError:
                errors.append(f"{filename}: gagal menyimpan file")
        if not imported:
            abort(400, errors[0] if errors else "Tidak ada DOCX yang diimpor")
        return jsonify(files=imported, errors=errors)

    @app.get("/api/docx/file/<entry_id>")
    def docx_file(entry_id: str):
        path = docx_library.file_path(entry_id)
        if path is None:
            abort(404, "DOCX tidak ditemukan")
        entry = docx_library.get(entry_id) or {}
        resp = send_file(
            path,
            mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            as_attachment=False,
            download_name=entry.get("name", "document.docx"),
            conditional=True,
        )
        resp.headers["Cache-Control"] = "private, max-age=600"
        return resp

    @app.get("/api/docx/document/<entry_id>")
    def docx_document(entry_id: str):
        entry = docx_library.get(entry_id)
        path = docx_library.file_path(entry_id)
        if entry is None or path is None:
            abort(404, "DOCX tidak ditemukan")
        try:
            blocks = docx_edit.read_blocks(path.read_bytes())
        except docx_edit.DocxEditError as exc:
            abort(400, str(exc))
        except OSError:
            abort(500, "Gagal membaca DOCX")
        return jsonify(file=entry, blocks=blocks)

    @app.post("/api/docx/<entry_id>/save")
    def docx_save(entry_id: str):
        entry = docx_library.get(entry_id)
        path = docx_library.file_path(entry_id)
        if entry is None or path is None:
            abort(404, "DOCX tidak ditemukan")
        data = request.get_json(silent=True) or {}
        mode = str(data.get("mode") or "copy").strip().lower()
        if mode not in ("copy", "overwrite"):
            abort(400, "Mode simpan tidak valid")
        try:
            output = docx_edit.rebuild_docx(path.read_bytes(), data.get("blocks"))
        except docx_edit.DocxEditError as exc:
            abort(400, str(exc))
        except OSError:
            abort(500, "Gagal membaca DOCX")
        if mode == "overwrite":
            try:
                updated = docx_library.replace_bytes(entry_id, output)
            except DocxStoreError as exc:
                abort(400, str(exc))
            if updated is None:
                abort(404, "DOCX tidak ditemukan")
            return jsonify(ok=True, mode=mode, file=updated)
        raw_name = data.get("name")
        name = (
            str(raw_name).strip()[:180]
            if isinstance(raw_name, str) and raw_name.strip()
            else (Path(entry["name"]).stem + " (edit).docx")
        )
        try:
            created = docx_library.import_bytes(name, output)
        except DocxStoreError as exc:
            abort(400, str(exc))
        return jsonify(ok=True, mode=mode, file=created)

    @app.delete("/api/docx")
    def docx_clear_all():
        before = _dir_stats(docx_store_path)[0]
        try:
            removed = docx_library.clear_all()
        except OSError:
            abort(500, "Gagal menghapus DOCX")
        after = _dir_stats(docx_store_path)[0]
        return jsonify(ok=True, removed=removed, freed=max(0, before - after))

    @app.delete("/api/docx/<entry_id>")
    def docx_delete(entry_id: str):
        if not docx_library.delete(entry_id):
            abort(404, "DOCX tidak ditemukan")
        return jsonify(ok=True)

    # ---- history (persisted in ~/.config/scrapix/history.json) ----
    @app.get("/api/history")
    def history_list():
        with history_lock:
            entries = read_history()
        scope = (request.args.get("scope") or "").strip().lower()
        items = [
            public_history_entry(e)
            for e in entries
            if _history_matches_scope(e, scope)
        ]
        return jsonify(history=items)

    def delete_history_scope(scope: str, delete_files: bool) -> dict:
        with history_lock:
            entries = read_history()
            removed = [e for e in entries if _history_matches_scope(e, scope)]
            kept = [e for e in entries if not _history_matches_scope(e, scope)]
            if not removed:
                return {"removed": 0, "deleted_files": 0, "freed": 0}
            try:
                write_history(kept)
            except OSError:
                abort(500, "Gagal menghapus riwayat")
            deleted = 0
            freed = 0
            if delete_files:
                base = outdir.resolve()
                candidate_paths: set[Path] = set()
                for entry in removed:
                    for item in entry.get("files") or []:
                        if not isinstance(item, dict):
                            continue
                        path = _safe_outdir_file(outdir, item.get("path"))
                        if path is not None:
                            candidate_paths.add(path)
                kept_paths: set[Path] = set()
                for entry in kept:
                    for item in entry.get("files") or []:
                        if not isinstance(item, dict):
                            continue
                        path = _safe_outdir_file(outdir, item.get("path"))
                        if path is not None:
                            kept_paths.add(path)
                dirs: set[Path] = set()
                for path in sorted(candidate_paths, key=lambda p: len(p.parts), reverse=True):
                    if path in kept_paths:
                        continue
                    try:
                        size = path.stat().st_size
                        path.unlink()
                        deleted += 1
                        freed += size
                        parent = path.parent
                        while parent != base and parent != parent.parent:
                            dirs.add(parent)
                            parent = parent.parent
                    except OSError:
                        continue
                for directory in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
                    try:
                        directory.rmdir()
                    except OSError:
                        pass
            return {
                "removed": len(removed),
                "deleted_files": deleted,
                "freed": freed,
            }

    @app.delete("/api/history")
    def history_clear():
        scope = (request.args.get("scope") or "").strip().lower()
        if scope not in ("", "all", "downloader", "convert", "anime", "comic"):
            abort(400, "Scope riwayat tidak valid")
        delete_files = (request.args.get("delete_files") or "").strip().lower() in (
            "1", "true", "yes",
        )
        result = delete_history_scope(scope or "all", delete_files)
        return jsonify(ok=True, **result)

    @app.delete("/api/history/<entry_id>")
    def history_delete(entry_id: str):
        with history_lock:
            entries = read_history()
            kept = [e for e in entries if str(e.get("id", "")) != entry_id]
            if len(kept) == len(entries):
                abort(404, "Riwayat tidak ditemukan")
            try:
                write_history(kept)
            except OSError:
                abort(500, "Gagal menghapus riwayat")
        return jsonify(ok=True)

    @app.get("/api/history/<entry_id>/files/<int:index>")
    def history_file(entry_id: str, index: int):
        with history_lock:
            entries = read_history()
        entry = next((e for e in entries if str(e.get("id", "")) == entry_id), None)
        if entry is None:
            abort(404, "Riwayat tidak ditemukan")
        files = entry.get("files") or []
        if not 0 <= index < len(files) or not isinstance(files[index], dict):
            abort(404, "File tidak ada")
        rel = files[index].get("path")
        if not isinstance(rel, str) or not rel:
            abort(404, "File tidak ada")
        base = outdir.resolve()
        try:
            target = (base / rel).resolve()
            target.relative_to(base)
        except (ValueError, OSError):
            abort(404, "File tidak ada")
        if not target.is_file():
            abort(404, "File tidak ada")
        inline = request.args.get("inline") == "1"
        return send_file(target, as_attachment=not inline)

    # ---- storage manager ----
    @app.get("/api/storage")
    def storage_summary():
        with history_lock:
            entries = read_history()
        history_stats: dict[str, dict] = {}
        for scope in ("downloader", "convert", "anime", "comic"):
            matched = [e for e in entries if _history_matches_scope(e, scope)]
            paths: dict[Path, int] = {}
            for entry in matched:
                for item in entry.get("files") or []:
                    if not isinstance(item, dict):
                        continue
                    path = _safe_outdir_file(outdir, item.get("path"))
                    if path is not None and path not in paths:
                        try:
                            paths[path] = path.stat().st_size
                        except OSError:
                            pass
            history_stats[scope] = {
                "count": len(matched),
                "bytes": sum(paths.values()),
            }
        reading_snap = reading.snapshot()
        outdir_bytes, outdir_files = _dir_stats(outdir)
        pdf_bytes, pdf_files = _dir_stats(pdf_store_path)
        inbox_bytes, inbox_files = _dir_stats(pdf_inbox_path)
        docx_bytes, docx_files = _dir_stats(docx_store_path)
        history_file_bytes = _file_bytes(history_path)
        reading_file_bytes = _file_bytes(reading_path)
        cookies_path = active_cookies()
        cookies_bytes = _file_bytes(cookies_path) if cookies_path else 0
        total = (
            outdir_bytes
            + pdf_bytes
            + inbox_bytes
            + docx_bytes
            + history_file_bytes
            + reading_file_bytes
            + cookies_bytes
        )
        return jsonify(
            history=history_stats,
            reading={
                "anime": len(reading_snap.get("anime_history") or []),
                "comic": len(reading_snap.get("comic_history") or []),
                "prefs": reading_snap.get("prefs") or {},
            },
            pdf={
                "count": len(pdf_library.list()),
                "bytes": pdf_bytes,
                "inbox_count": inbox_files,
                "inbox_bytes": inbox_bytes,
            },
            docx={
                "count": len(docx_library.list()),
                "bytes": docx_bytes,
            },
            outdir={"count": outdir_files, "bytes": outdir_bytes},
            meta={
                "history_bytes": history_file_bytes,
                "reading_bytes": reading_file_bytes,
                "cookies_bytes": cookies_bytes,
            },
            total_bytes=total,
        )

    # ---- Toolkit & Kompres: media tools, music, notes, network, Nebeng ----
    MEDIA_TOOL_OPS = {
        "image_compress", "trim_media", "extract_audio", "video_gif",
        "video_compress", "strip_metadata", "pdf_compress",
    }

    def run_media_tool_job(job: Job, op: str, src: Path, options: dict, workdir: Path) -> None:
        if not _begin_job(job):
            shutil.rmtree(workdir, ignore_errors=True)
            return
        stage = _job_stage(job.id)
        cancel = job.is_cancelled
        job.log(f"Mulai {op}: {src.name}")
        try:
            stage.mkdir(parents=True, exist_ok=True)
            if cancel():
                raise JobCancelled()
            outputs = _with_cancel(
                file_tools.process_media, op, src, stage, options or {}, cancel=cancel
            )
            if cancel():
                raise JobCancelled()
            if not outputs:
                raise file_tools.ToolkitError("Tidak ada file hasil.")
            moved = _commit_stage(stage, outdir)
            if not moved:
                raise file_tools.ToolkitError("Tidak ada file hasil.")
            job.files = moved
            job.log("Selesai: " + ", ".join(p.name for p in moved))
            record_history(
                job, "", "convert", None, None, src.name, "", "Alat Media", ""
            )
            job.finish("done")
        except JobCancelled:
            _drop_stage(stage)
            job.files = []
            job.log("Dibatalkan")
            job.finish("cancelled", "Dibatalkan")
        except (file_tools.ToolkitError, cv.ConversionError, dl.DownloadFailed) as exc:
            _drop_stage(stage)
            job.files = []
            job.log("Gagal: " + str(exc))
            job.finish("error", _short(str(exc)))
        except Exception as exc:
            _drop_stage(stage)
            job.files = []
            job.log("Error: " + str(exc))
            job.finish("error", _short(f"Error tak terduga: {exc}"))
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    @app.get("/api/files/list")
    def fm_list():
        try:
            return jsonify(file_tools.list_dir(outdir, request.args.get("path", "")))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))
        except OSError as exc:
            abort(500, str(exc))

    @app.post("/api/files/mkdir")
    def fm_mkdir():
        data = request.get_json(silent=True) or {}
        try:
            return jsonify(file_tools.mkdir(outdir, data.get("path", ""), data.get("name", "")))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))
        except OSError as exc:
            abort(500, str(exc))

    @app.post("/api/files/rename")
    def fm_rename():
        data = request.get_json(silent=True) or {}
        try:
            return jsonify(file_tools.rename(outdir, data.get("path", ""), data.get("new_name", "")))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))
        except OSError as exc:
            abort(500, str(exc))

    @app.post("/api/files/delete")
    def fm_delete():
        data = request.get_json(silent=True) or {}
        paths = data.get("paths")
        if not isinstance(paths, list):
            abort(400, "Daftar file tidak valid")
        try:
            removed = file_tools.delete_paths(outdir, [str(p) for p in paths])
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))
        except OSError as exc:
            abort(500, str(exc))
        return jsonify(ok=True, removed=removed)

    @app.post("/api/files/extract")
    def fm_extract():
        data = request.get_json(silent=True) or {}
        try:
            return jsonify(file_tools.extract_archive(
                outdir, data.get("path", ""), data.get("dest")
            ))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))
        except OSError as exc:
            abort(500, str(exc))

    @app.post("/api/files/compress")
    def fm_compress():
        data = request.get_json(silent=True) or {}
        paths = data.get("paths")
        if not isinstance(paths, list) or not paths:
            abort(400, "Pilih file yang mau dikompres")
        try:
            return jsonify(file_tools.compress_archive(
                outdir, [str(p) for p in paths], data.get("name", ""), data.get("fmt", "zip")
            ))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))
        except OSError as exc:
            abort(500, str(exc))

    @app.get("/api/files/search")
    def fm_search():
        try:
            return jsonify(files=file_tools.search_files(outdir, request.args.get("q", "")))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))
        except OSError as exc:
            abort(500, str(exc))

    @app.get("/api/files/duplicates")
    def fm_duplicates():
        try:
            return jsonify(groups=file_tools.duplicate_files(outdir))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))
        except OSError as exc:
            abort(500, str(exc))

    @app.get("/api/files/large")
    def fm_large():
        try:
            min_mb = max(0.0, min(100000.0, float(request.args.get("min_mb", "10"))))
        except ValueError:
            min_mb = 10.0
        try:
            return jsonify(files=file_tools.large_files(outdir, min_mb=min_mb))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))
        except OSError as exc:
            abort(500, str(exc))

    def _fm_file_path() -> Path:
        try:
            return file_tools.file_path_for_download(outdir, request.args.get("path", ""))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))
        except OSError as exc:
            abort(500, str(exc))

    @app.get("/api/files/download")
    def fm_download():
        path = _fm_file_path()
        return send_file(path, as_attachment=True, download_name=path.name, conditional=True)

    @app.get("/api/files/raw")
    def fm_raw():
        path = _fm_file_path()
        return send_file(path, as_attachment=False, download_name=path.name, conditional=True)

    @app.get("/api/files/text")
    def fm_text():
        try:
            return jsonify(file_tools.read_text_file(outdir, request.args.get("path", "")))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))
        except OSError as exc:
            abort(500, str(exc))

    @app.post("/api/files/write")
    def fm_write():
        data = request.get_json(silent=True) or {}
        try:
            return jsonify(file_tools.write_text_file(
                outdir, data.get("path", ""), data.get("content", "")
            ))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))
        except OSError as exc:
            abort(500, str(exc))

    @app.post("/api/files/upload")
    def fm_upload():
        uploads = request.files.getlist("files") or request.files.getlist("file")
        if not uploads:
            abort(400, "Pilih file dulu")
        folder = str(request.form.get("path") or "")
        imported: list[dict] = []
        errors: list[str] = []
        for upload in uploads[:50]:
            filename = upload.filename or "file"
            raw = upload.stream.read(MAX_UPLOAD_BYTES + 1)
            if len(raw) > MAX_UPLOAD_BYTES:
                errors.append(f"{filename}: file terlalu besar")
                continue
            try:
                imported.append(file_tools.save_upload(outdir, folder, filename, raw))
            except file_tools.ToolkitError as exc:
                errors.append(f"{filename}: {exc}")
            except OSError:
                errors.append(f"{filename}: gagal menyimpan")
        if not imported:
            abort(400, errors[0] if errors else "Tidak ada file yang diimpor")
        return jsonify(files=imported, errors=errors)

    @app.post("/api/tools/media")
    def media_tool_start():
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            abort(400, "Pilih file dulu")
        op = str(request.form.get("op") or "").strip().lower()
        if op not in MEDIA_TOOL_OPS:
            abort(400, "Operasi media tidak dikenal")
        safe_name = Path(str(upload.filename).replace("\\", "/")).name or "input.bin"
        raw = upload.stream.read(MAX_UPLOAD_BYTES + 1)
        if len(raw) > MAX_UPLOAD_BYTES:
            abort(413, "File terlalu besar (maks 200 MB)")
        if not raw:
            abort(400, "File kosong")
        workdir = Path(tempfile.mkdtemp(prefix="scrapix-tool-"))
        src = workdir / safe_name
        src.write_bytes(raw)
        options = {}
        for key in ("quality", "max_side", "format", "start", "end", "target_mb"):
            value = request.form.get(key)
            if value not in (None, ""):
                options[key] = value
        job = Job(id=uuid.uuid4().hex[:12])
        with lock:
            jobs[job.id] = job
            while len(jobs) > MAX_JOBS:
                old = next(
                    (k for k, j in jobs.items() if j.status in ("done", "error", "cancelled")),
                    None,
                )
                if old is None:
                    break
                del jobs[old]
        pool.submit(run_media_tool_job, job, op, src, options, workdir)
        return jsonify(id=job.id), 202

    def _youtube_url(raw) -> str:
        url = raw.strip() if isinstance(raw, str) else ""
        if not url.startswith(("http://", "https://")):
            raise ValueError("Link YouTube harus diawali http:// atau https://")
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if not (host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")):
            raise ValueError("Hanya link YouTube yang didukung untuk Music.")
        return url

    def _music_library() -> dict:
        return {
            "tracks": file_tools.music_list(outdir),
            "favorites": tools_music.favorites(),
            "playlists": tools_music.playlists(),
        }

    @app.get("/api/music/list")
    def music_list():
        try:
            return jsonify(**_music_library())
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))
        except music_store.MusicStoreError as exc:
            abort(400, str(exc))
        except OSError as exc:
            abort(500, str(exc))

    @app.get("/api/music/favorites")
    def music_favorites_get():
        return jsonify(favorites=tools_music.favorites())

    @app.post("/api/music/favorites")
    def music_favorites_set():
        data = request.get_json(silent=True) or {}
        try:
            favorites = tools_music.set_favorites(data.get("favorites"))
        except music_store.MusicStoreError as exc:
            abort(400, str(exc))
        return jsonify(favorites=favorites)

    @app.get("/api/music/playlists")
    def music_playlists_list():
        return jsonify(playlists=tools_music.playlists())

    @app.post("/api/music/playlists")
    def music_playlists_save():
        data = request.get_json(silent=True) or {}
        try:
            playlist = tools_music.save_playlist(data)
        except music_store.MusicStoreError as exc:
            abort(400, str(exc))
        return jsonify(playlist=playlist)

    @app.delete("/api/music/playlists/<playlist_id>")
    def music_playlists_delete(playlist_id: str):
        try:
            deleted = tools_music.delete_playlist(playlist_id)
        except music_store.MusicStoreError as exc:
            abort(400, str(exc))
        if not deleted:
            abort(404, "Playlist tidak ditemukan")
        return jsonify(ok=True)

    @app.post("/api/music/search")
    def music_search():
        data = request.get_json(silent=True) or {}
        query = data.get("query")
        if not isinstance(query, str) or not query.strip():
            abort(400, "Masukkan judul lagu untuk dicari.")
        limit = _int_or_none(data.get("limit"), 1, 30) or 12
        try:
            results = dl.search_music(query, limit=limit)
        except dl.DownloadFailed as exc:
            return jsonify(error=_short(str(exc))), 422
        return jsonify(results=results)

    @app.post("/api/music/download")
    def music_download():
        data = request.get_json(silent=True) or {}
        try:
            url = _youtube_url(data.get("url"))
        except ValueError as exc:
            abort(400, str(exc))
        abr = _int_or_none(data.get("abr"), 64, 320) or 192
        raw_title = data.get("title")
        title = raw_title.strip()[:200] if isinstance(raw_title, str) else ""
        raw_thumb = data.get("thumbnail")
        thumbnail = (
            raw_thumb.strip()[:2000]
            if isinstance(raw_thumb, str)
            and raw_thumb.strip().startswith(("http://", "https://"))
            else ""
        )
        job = Job(id=uuid.uuid4().hex[:12])
        with lock:
            jobs[job.id] = job
            while len(jobs) > MAX_JOBS:
                old = next(
                    (k for k, j in jobs.items() if j.status in ("done", "error", "cancelled")),
                    None,
                )
                if old is None:
                    break
                del jobs[old]
        pool.submit(
            run_job, job, url, "audio", None, abr, title, thumbnail, "", "Music"
        )
        return jsonify(id=job.id), 202

    @app.get("/api/music/lyrics")
    def music_lyrics():
        try:
            return jsonify(lyrics=file_tools.music_lyrics(outdir, request.args.get("path", "")))
        except file_tools.ToolkitError as exc:
            abort(404, str(exc))

    @app.get("/api/music/art")
    def music_art():
        try:
            data, mime = file_tools.music_art(outdir, request.args.get("path", ""))
        except file_tools.ToolkitError as exc:
            if "tidak ditemukan" in str(exc).lower() or "bukan file" in str(exc).lower():
                abort(404, str(exc))
            abort(400, str(exc))
        resp = Response(data, mimetype=mime or "image/jpeg")
        resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    # ---- File Manager v2 (/api/fm/*) ----

    def _fm_abort(exc: Exception):
        message = str(exc)
        if "tidak ditemukan" in message.lower():
            abort(404, message)
        abort(400, message)

    @app.get("/api/fm/roots")
    def fm_api_roots():
        return jsonify(file_manager.roots_info())

    @app.get("/api/fm/list")
    def fm_api_list():
        try:
            counts = request.args.get("counts", "") in ("1", "true", "yes")
            return jsonify(file_manager.list_dir(
                request.args.get("root", "app"),
                request.args.get("path", ""),
                counts=counts,
            ))
        except fm_service.FmError as exc:
            _fm_abort(exc)

    @app.get("/api/fm/counts")
    def fm_api_counts():
        try:
            return jsonify(file_manager.counts(
                request.args.get("root", "app"),
                request.args.getlist("path"),
            ))
        except fm_service.FmError as exc:
            _fm_abort(exc)

    @app.get("/api/fm/search")
    def fm_api_search():
        try:
            return jsonify(file_manager.search(
                request.args.get("root", "app"),
                request.args.get("path", ""),
                request.args.get("q", ""),
                limit=_int_or_none(request.args.get("limit"), 1, 500) or 100,
            ))
        except fm_service.FmError as exc:
            _fm_abort(exc)

    @app.get("/api/fm/duplicates")
    def fm_api_duplicates():
        try:
            return jsonify(file_manager.duplicates(
                request.args.get("root", "app"),
                request.args.get("path", ""),
            ))
        except fm_service.FmError as exc:
            _fm_abort(exc)

    @app.get("/api/fm/large")
    def fm_api_large():
        min_mb = 10.0
        try:
            raw = request.args.get("min_mb")
            if raw not in (None, ""):
                min_mb = max(0.0, float(raw))
        except ValueError:
            abort(400, "min_mb harus berupa angka.")
        try:
            return jsonify(file_manager.large_files(
                request.args.get("root", "app"),
                request.args.get("path", ""),
                int(min_mb * 1024 * 1024),
                limit=_int_or_none(request.args.get("limit"), 1, 500) or 100,
            ))
        except fm_service.FmError as exc:
            _fm_abort(exc)

    @app.get("/api/fm/info")
    def fm_api_info():
        try:
            include_hash = request.args.get("hash", "") in ("1", "true", "yes")
            return jsonify(file_manager.info(
                request.args.get("root", "app"),
                request.args.get("path", ""),
                include_hash=include_hash,
            ))
        except fm_service.FmError as exc:
            _fm_abort(exc)

    @app.get("/api/fm/hash")
    def fm_api_hash():
        try:
            return jsonify(file_manager.hash_file(
                request.args.get("root", "app"),
                request.args.get("path", ""),
            ))
        except fm_service.FmError as exc:
            _fm_abort(exc)

    @app.get("/api/fm/locate")
    def fm_api_locate():
        try:
            return jsonify(file_manager.locate(
                request.args.get("root", "app"),
                request.args.get("path", ""),
            ))
        except fm_service.FmError as exc:
            _fm_abort(exc)

    @app.get("/api/fm/disk")
    def fm_api_disk():
        try:
            return jsonify(file_manager.disk_stats(
                request.args.get("root", "app"),
                request.args.get("path", ""),
            ))
        except fm_service.FmError as exc:
            _fm_abort(exc)

    @app.get("/api/fm/stats")
    def fm_api_stats():
        try:
            return jsonify(file_manager.stats(
                request.args.get("root", "app"),
                request.args.get("path", ""),
            ))
        except fm_service.FmError as exc:
            _fm_abort(exc)

    @app.post("/api/fm/mkdir")
    def fm_api_mkdir():
        data = request.get_json(silent=True) or {}
        try:
            entry = file_manager.mkdir(
                data.get("root", "app"),
                data.get("path", ""),
                data.get("name", ""),
            )
        except fm_service.FmError as exc:
            _fm_abort(exc)
        return jsonify(ok=True, entry=entry)

    @app.post("/api/fm/rename")
    def fm_api_rename():
        data = request.get_json(silent=True) or {}
        try:
            entry = file_manager.rename(
                data.get("root", "app"),
                data.get("path", ""),
                data.get("new_name", ""),
            )
        except fm_service.FmError as exc:
            _fm_abort(exc)
        return jsonify(ok=True, entry=entry)

    @app.post("/api/fm/delete")
    def fm_api_delete():
        data = request.get_json(silent=True) or {}
        try:
            result = file_manager.delete(data.get("root", "app"), data.get("paths"))
        except fm_service.FmError as exc:
            _fm_abort(exc)
        return jsonify(ok=True, deleted=result.get("deleted", []))

    @app.post("/api/fm/copy")
    def fm_api_copy():
        data = request.get_json(silent=True) or {}
        try:
            result = file_manager.copy_or_move(
                data.get("root", "app"),
                data.get("paths"),
                data.get("dest_root") or data.get("root", "app"),
                data.get("dest_path", ""),
                move=False,
            )
        except fm_service.FmError as exc:
            _fm_abort(exc)
        return jsonify(ok=True, paths=result.get("paths", []))

    @app.post("/api/fm/move")
    def fm_api_move():
        data = request.get_json(silent=True) or {}
        try:
            result = file_manager.copy_or_move(
                data.get("root", "app"),
                data.get("paths"),
                data.get("dest_root") or data.get("root", "app"),
                data.get("dest_path", ""),
                move=True,
            )
        except fm_service.FmError as exc:
            _fm_abort(exc)
        return jsonify(ok=True, paths=result.get("paths", []))

    @app.post("/api/fm/compress")
    def fm_api_compress():
        data = request.get_json(silent=True) or {}
        try:
            entry = file_manager.compress(
                data.get("root", "app"),
                data.get("path", ""),
                data.get("paths"),
                data.get("name", "") if isinstance(data.get("name"), str) else "",
            )
        except fm_service.FmError as exc:
            _fm_abort(exc)
        return jsonify(ok=True, entry=entry)

    @app.post("/api/fm/upload")
    def fm_api_upload():
        uploads = request.files.getlist("files") or request.files.getlist("file")
        if not uploads:
            abort(400, "Pilih file dulu")
        try:
            entries = file_manager.upload(
                request.form.get("root", "app"),
                request.form.get("path", ""),
                uploads[:50],
            )
        except fm_service.FmError as exc:
            _fm_abort(exc)
        return jsonify(ok=True, entries=entries)

    @app.get("/api/fm/download")
    def fm_api_download():
        try:
            path = file_manager.file_for_send(
                request.args.get("root", "app"),
                request.args.get("path", ""),
            )
        except fm_service.FmError as exc:
            _fm_abort(exc)
        return send_file(path, as_attachment=True, download_name=path.name, conditional=True)

    @app.get("/api/fm/raw")
    def fm_api_raw():
        try:
            path = file_manager.file_for_send(
                request.args.get("root", "app"),
                request.args.get("path", ""),
            )
        except fm_service.FmError as exc:
            _fm_abort(exc)
        resp = send_file(path, as_attachment=False, download_name=path.name, conditional=True)
        resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    @app.get("/api/fm/text")
    def fm_api_read_text():
        try:
            return jsonify(file_manager.read_text(
                request.args.get("root", "app"),
                request.args.get("path", ""),
            ))
        except fm_service.FmError as exc:
            _fm_abort(exc)

    @app.post("/api/fm/text")
    def fm_api_write_text():
        data = request.get_json(silent=True) or {}
        try:
            entry = file_manager.write_text(
                data.get("root", "app"),
                data.get("path", ""),
                data.get("content", ""),
            )
        except fm_service.FmError as exc:
            _fm_abort(exc)
        return jsonify(ok=True, file=entry)

    @app.get("/api/fm/thumb")
    def fm_api_thumb():
        try:
            raw_width = request.args.get("w", "1600")
            try:
                width = int(raw_width)
            except ValueError:
                width = 1600
            thumb = file_manager.thumbnail(
                request.args.get("root", "app"),
                request.args.get("path", ""),
                width=width,
            )
        except fm_service.FmError as exc:
            _fm_abort(exc)
        resp = send_file(thumb, mimetype="image/jpeg", conditional=True)
        resp.headers["Cache-Control"] = "private, max-age=86400"
        return resp

    @app.get("/api/notes")
    def notes_list():
        return jsonify(notes=tools_notes.notes())

    @app.post("/api/notes")
    def notes_save():
        data = request.get_json(silent=True) or {}
        try:
            note = tools_notes.save_note(data)
        except notes_store.NotesStoreError as exc:
            abort(400, str(exc))
        return jsonify(ok=True, note=note)

    @app.delete("/api/notes/<note_id>")
    def notes_delete(note_id: str):
        if not tools_notes.delete_note(note_id):
            abort(404, "Catatan tidak ditemukan")
        return jsonify(ok=True)

    @app.get("/api/reminders")
    def reminders_list():
        return jsonify(reminders=tools_notes.reminders())

    @app.post("/api/reminders")
    def reminders_save():
        data = request.get_json(silent=True) or {}
        try:
            reminder = tools_notes.save_reminder(data)
        except notes_store.NotesStoreError as exc:
            abort(400, str(exc))
        return jsonify(ok=True, reminder=reminder)

    @app.delete("/api/reminders/<reminder_id>")
    def reminders_delete(reminder_id: str):
        if not tools_notes.delete_reminder(reminder_id):
            abort(404, "Pengingat tidak ditemukan")
        return jsonify(ok=True)

    @app.route("/api/tools/echo", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    def tool_echo():
        return jsonify(
            ok=True,
            method=request.method,
            args=dict(request.args),
            headers={k: v for k, v in request.headers.items()},
            content_type=request.content_type or "",
            json=request.get_json(silent=True),
            body=request.get_data(as_text=True)[:100000],
        )

    @app.post("/api/tools/dns")
    def tool_dns():
        data = request.get_json(silent=True) or {}
        record_type = data.get("type") or data.get("record_type") or "A"
        try:
            return jsonify(file_tools.dns_lookup(
                data.get("host"), str(record_type)
            ))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))

    @app.post("/api/tools/tls")
    def tool_tls():
        data = request.get_json(silent=True) or {}
        target = data.get("url") or data.get("host") or data.get("target") or ""
        port = data.get("port")
        if port in (None, ""):
            port = None
        try:
            return jsonify(file_tools.tls_inspect(target, port=port))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))

    @app.post("/api/tools/ping")
    def tool_ping():
        data = request.get_json(silent=True) or {}
        try:
            return jsonify(file_tools.ping_host(str(data.get("host") or ""), int(data.get("count") or 3)))
        except (file_tools.ToolkitError, ValueError) as exc:
            abort(400, str(exc))

    @app.post("/api/tools/port")
    def tool_port():
        data = request.get_json(silent=True) or {}
        try:
            port = int(data.get("port"))
        except (TypeError, ValueError):
            abort(400, "Port tidak valid")
        try:
            return jsonify(file_tools.check_port(str(data.get("host") or ""), port))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))

    @app.post("/api/tools/wol")
    def tool_wol():
        data = request.get_json(silent=True) or {}
        try:
            return jsonify(file_tools.wake_on_lan(str(data.get("mac") or "")))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))

    @app.post("/api/tools/http")
    def tool_http():
        data = request.get_json(silent=True) or {}
        headers = data.get("headers")
        if isinstance(headers, str):
            parsed = {}
            for line in headers.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    if k.strip():
                        parsed[k.strip()] = v.strip()
            headers = parsed
        if not isinstance(headers, dict):
            headers = {}
        try:
            return jsonify(file_tools.http_test(
                str(data.get("url") or ""),
                str(data.get("method") or "GET").upper(),
                headers=headers,
                body=data.get("body") if isinstance(data.get("body"), str) else None,
            ))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))

    @app.post("/api/tools/hash")
    def tool_hash():
        data = request.get_json(silent=True) or {}
        try:
            return jsonify(file_tools.hash_text(
                str(data.get("text") or ""), str(data.get("algo") or "sha256")
            ))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))

    @app.post("/api/tools/base64")
    def tool_base64():
        data = request.get_json(silent=True) or {}
        try:
            return jsonify(file_tools.base64_transform(
                str(data.get("text") or ""), str(data.get("mode") or "encode")
            ))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))

    @app.post("/api/tools/json")
    def tool_json():
        data = request.get_json(silent=True) or {}
        try:
            return jsonify(file_tools.json_tool(
                str(data.get("text") or ""), str(data.get("mode") or "format")
            ))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))

    @app.post("/api/tools/qr")
    def tool_qr():
        data = request.get_json(silent=True) or {}
        try:
            return jsonify(data_url=file_tools.qr_data_url(str(data.get("text") or "")))
        except file_tools.ToolkitError as exc:
            abort(400, str(exc))

    @app.post("/api/tools/backup")
    def tool_backup():
        try:
            target_dir = outdir / "Backups"
            target_dir.mkdir(parents=True, exist_ok=True)
            name = time.strftime("scrapix-backup-%Y%m%d-%H%M%S.zip")
            target = target_dir / name
            count = 0
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
                if outdir.is_dir():
                    for path in sorted(outdir.rglob("*")):
                        if not path.is_file():
                            continue
                        rel = path.relative_to(outdir)
                        if rel.parts and (rel.parts[0] == "Backups" or rel.parts[0].startswith(".scrapix-")):
                            continue
                        arc = path.name if len(str(rel)) > 240 else str(rel)
                        zf.write(path, arc)
                        count += 1
                        if count > 5000:
                            break
            return jsonify(ok=True, name=name, path=str(target.relative_to(outdir)), size=target.stat().st_size, files=count)
        except OSError as exc:
            abort(500, f"Gagal backup: {exc}")

    @app.get("/api/tools/backups")
    def tool_backups():
        backup_dir = outdir / "Backups"
        if not backup_dir.is_dir():
            return jsonify(backups=[])
        items = []
        try:
            candidates = list(backup_dir.glob("*.zip"))
        except OSError:
            candidates = []
        for path in candidates:
            try:
                if not path.is_file():
                    continue
                st = path.stat()
            except OSError:
                continue
            items.append({
                "name": path.name,
                "size": int(st.st_size),
                "mtime": float(st.st_mtime),
                "path": f"Backups/{path.name}",
            })
        items.sort(key=lambda item: item["mtime"], reverse=True)
        return jsonify(backups=items[:50])

    def _nebeng_public() -> dict:
        try:
            status = dict(nebeng_server.status())
        except Exception as exc:
            return {"running": False, "error": str(exc), "members": []}
        result = {}
        for key, value in status.items():
            result[key] = str(value) if isinstance(value, Path) else value
        if result.get("running"):
            try:
                result["members"] = json.loads(
                    json.dumps(nebeng_server.members(None))
                )
            except Exception:
                result["members"] = []
        else:
            result["members"] = []
        if result.get("running") and result.get("url") and not result.get("qr"):
            try:
                result["qr"] = file_tools.qr_data_url(str(result["url"]))
            except Exception:
                pass
        return result

    @app.post("/api/nebeng/start")
    def nebeng_start():
        try:
            nebeng_server.start()
        except Exception as exc:
            abort(500, f"Gagal memulai Nebeng: {exc}")
        return jsonify(_nebeng_public())

    @app.post("/api/nebeng/stop")
    def nebeng_stop():
        try:
            nebeng_server.stop()
        except Exception:
            pass
        return jsonify(_nebeng_public())

    @app.get("/api/nebeng/status")
    def nebeng_status():
        return jsonify(_nebeng_public())

    return app


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="scrapix-web",
        description="Scrapix web app (installable PWA). Open it in Chrome.",
    )
    parser.add_argument("-o", "--output", type=Path, default=DEFAULT_OUTPUT,
                        help="folder tujuan (default: ~/Downloads/Scrapix)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="alamat bind (default 127.0.0.1, hanya perangkat ini)")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("-c", "--cookies", type=Path, default=None,
                        help="file cookies.txt (Netscape) buat konten yang butuh login")
    parser.add_argument("--fm-root", action="append", default=None,
                        metavar="PATH",
                        help="tambah root folder untuk File Manager (boleh diulang)")
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    outdir = args.output.expanduser()
    cookies = args.cookies.expanduser() if args.cookies else None
    if cookies is not None and not cookies.is_file():
        parser.error(f"file cookies tidak ditemukan: {cookies}")
    loopback = args.host in ("127.0.0.1", "localhost", "::1")
    allowed = {f"127.0.0.1:{args.port}", f"localhost:{args.port}"} if loopback else None
    if not loopback:
        print("PERINGATAN: server dibuka ke jaringan dan TIDAK punya login. "
              "Siapa pun di jaringan itu bisa memakainya.")

    app = create_app(
        outdir,
        allow_any_url=os.environ.get("SCRAPIX_ALLOW_ANY_URL") == "1",
        allowed_hosts=allowed,
        cookies=cookies,
        fm_roots=args.fm_root,
    )
    status = "cookies aktif" if cookies else "tanpa cookies"
    print(f"Scrapix web: http://localhost:{args.port}   (simpan ke {outdir}, {status})")
    app.run(host=args.host, port=args.port, threaded=True)
