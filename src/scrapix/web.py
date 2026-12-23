from __future__ import annotations

import argparse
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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin

import requests
from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

from . import __version__
from . import anime as anime_mod
from . import comic as comic_mod
from . import comic_comick
from . import comic_shinigami
from . import converter as cv
from . import downloader as dl
from .pdf_store import MAX_PDF_BYTES, PdfStore, PdfStoreError
from .sites import SITES, detect_site

STATIC = Path(__file__).parent / "static"
MAX_JOBS = 50
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
DEFAULT_OUTPUT = Path.home() / "Downloads" / "Scrapix"
DEFAULT_COOKIE_STORE = Path.home() / ".config" / "scrapix" / "cookies.txt"
MAX_COOKIE_BYTES = 512 * 1024
DEFAULT_HISTORY_STORE = Path.home() / ".config" / "scrapix" / "history.json"
DEFAULT_PDF_STORE = Path.home() / ".config" / "scrapix" / "pdfs"
MAX_HISTORY = 100
MAX_PDF_IMPORT_FILES = 50
COMIC_SOURCE_CONFIG = {
    "mangadex": {
        "label": comic_mod.PROVIDER_LABEL,
        "module": comic_mod,
        "headers": {"Referer": "https://mangadex.org/"},
    },
    "comick": {
        "label": comic_comick.PROVIDER_LABEL,
        "module": comic_comick,
        "headers": dict(comic_comick.COVER_HEADERS),
    },
    "shinigami": {
        "label": comic_shinigami.PROVIDER_LABEL,
        "module": comic_shinigami,
        "headers": dict(comic_shinigami.IMAGE_HEADERS),
    },
}


def _mime_for(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


@dataclass
class Job:
    id: str
    status: str = "queued"  # queued | running | done | error
    done: int = 0
    total: int | None = None
    message: str = ""
    files: list[Path] = field(default_factory=list)

    def public(self) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "done": self.done,
            "total": self.total,
            "message": self.message,
            "files": [
                {
                    "name": p.name,
                    "size": p.stat().st_size if p.exists() else 0,
                    "mime": _mime_for(p),
                }
                for p in self.files
            ],
        }


def _short(msg: str) -> str:
    msg = msg.replace("ERROR: ", "", 1).strip()
    return msg if len(msg) <= 300 else msg[:297] + "..."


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
    pdf_store: str | Path | None = None,
    pdf_inbox: str | Path | None = None,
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
        if request.method in ("POST", "DELETE") and not request.is_json:
            upload = (
                request.headers.get("X-Scrapix-Request") == "1"
                and request.mimetype == "multipart/form-data"
                and request.path in ("/api/convert", "/api/pdf/import")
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

    def run_job(
        job: Job, url: str, kind: str, height: int | None, abr: int | None,
        title: str = "", thumbnail: str = "",
    ) -> None:
        job.status = "running"
        cookie = active_cookies()
        site = detect_site(url)
        site_key = site.key if site else ""
        site_label = site.label if site else "Situs"

        def on_progress(done: int, total: int | None) -> None:
            job.done, job.total = done, total

        try:
            if kind == "slideshow":
                path = dl.download_slideshow(url, outdir, cookies=cookie)
                job.files = [path] if path else []
            elif kind == "image":
                # Hold the same lock as gallery-dl so two image jobs don't mix
                # their folder diff or stomp on gallery-dl's global config.
                with dl.GALLERY_LOCK:
                    before = _snapshot(outdir)
                    code = dl.download_images(url, outdir, cookies=cookie)
                    new = sorted(_snapshot(outdir) - before)
                if not new:
                    prefix = f"gallery-dl gagal (kode {code}). " if code != 0 else ""
                    raise dl.DownloadFailed(
                        f"{prefix}Tidak ada gambar yang terunduh. Konten ini mungkin butuh "
                        "login/cookies, atau link ini bukan post gambar."
                    )
                job.files = new
            else:
                path = dl.download_media(
                    url, outdir, kind=kind, height=height, abr=abr,
                    on_progress=on_progress, cookies=cookie,
                )
                job.files = [path] if path else []
            record_history(
                job, url, kind, height, abr, title, site_key, site_label, thumbnail
            )
            job.status = "done"
        except dl.DownloadFailed as e:
            job.status, job.message = "error", _short(str(e))
        except Exception as e:  # keep the server alive whatever happens
            job.status, job.message = "error", f"Error tak terduga: {e}"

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
                old = next((k for k, j in jobs.items() if j.status in ("done", "error")), None)
                if old is None:
                    break
                del jobs[old]
        pool.submit(run_job, job, url, kind, height, abr, title, thumbnail)
        return jsonify(id=job.id), 202

    def run_convert_job(
        job: Job, op_id: str, files: list[Path], workdir: Path, title: str
    ) -> None:
        job.status = "running"
        try:
            outputs = cv.convert(op_id, files, outdir)
            if not outputs:
                raise cv.ConversionError("Tidak ada file hasil konversi.")
            job.files = outputs
            record_history(job, "", "convert", None, None, title, "", "Konverter", "")
            job.status = "done"
        except cv.ConversionError as e:
            job.status, job.message = "error", _short(str(e))
        except Exception as e:
            job.status, job.message = "error", _short(f"Error tak terduga: {e}")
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
                old = next((k for k, j in jobs.items() if j.status in ("done", "error")), None)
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
        job.status = "running"
        try:
            stream = anime_mod.resolve_stream(show, ep, mode)
            try:
                token = register_hls(stream["url"], stream.get("headers"))
            except ValueError as e:
                raise anime_mod.AnimeError(str(e))
            # The bundled Android FFmpeg has no TLS/HTTPS protocol, so ffmpeg reads
            # the HLS playlist/segments from our local tokenized HTTP proxy.
            local_stream = dict(stream)
            local_stream["url"] = f"{local_base}/api/anime/hls/{token}"
            local_stream["headers"] = {}
            path = anime_mod.download_episode(local_stream, outdir, title)
            job.files = [path]
            record_history(
                job, "", "anime", None, None, title, "", "Anime",
                thumbnail=thumbnail, show_id=show, episode=ep,
                show_title=show_title or title,
            )
            job.status = "done"
        except anime_mod.AnimeError as e:
            job.status, job.message = "error", _short(str(e))
        except Exception as e:
            job.status, job.message = "error", _short(f"Error tak terduga: {e}")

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
                old = next((k for k, j in jobs.items() if j.status in ("done", "error")), None)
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

    @app.get("/api/jobs/<job_id>/files/<int:index>")
    def job_file(job_id: str, index: int):
        job = get_job(job_id)
        if not 0 <= index < len(job.files) or not job.files[index].exists():
            abort(404, "File tidak ada")
        return send_file(job.files[index], as_attachment=True)

    # ---- comics (MangaDex + Comick) ----
    def comic_provider():
        source = (request.args.get("source") or "mangadex").strip().lower()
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
        except comic_mod.ComicError as exc:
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
        except comic_mod.ComicError as exc:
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
        except comic_mod.ComicError as exc:
            return jsonify(error=_short(str(exc))), comic_error_status(exc)
        return jsonify(comic=localize_comic_item(data, source))

    @app.get("/api/comic/chapters/<manga_id>")
    def comic_chapters(manga_id: str):
        source, config = comic_provider()
        lang = (request.args.get("lang") or "").strip().lower()
        try:
            data = config["module"].chapters(manga_id, lang)
        except comic_mod.ComicError as exc:
            return jsonify(error=_short(str(exc))), comic_error_status(exc)
        return jsonify(data)

    @app.get("/api/comic/chapter/<chapter_id>")
    def comic_chapter(chapter_id: str):
        source, config = comic_provider()
        try:
            data = config["module"].chapter_pages(chapter_id)
        except comic_mod.ComicError as exc:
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

    @app.get("/api/comic/image/<token>")
    def comic_image(token: str):
        with comic_token_lock:
            entry = comic_tokens.get(token)
        if not entry or entry["expires"] < time.time():
            abort(404, "Gambar tidak ditemukan atau sudah kedaluwarsa")
        headers = {"User-Agent": comic_mod.UA}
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

    @app.delete("/api/pdf/<entry_id>")
    def pdf_delete(entry_id: str):
        if not pdf_library.delete(entry_id):
            abort(404, "PDF tidak ditemukan")
        return jsonify(ok=True)

    # ---- history (persisted in ~/.config/scrapix/history.json) ----
    @app.get("/api/history")
    def history_list():
        with history_lock:
            entries = read_history()
        items = [public_history_entry(e) for e in entries]
        scope = (request.args.get("scope") or "").strip().lower()
        if scope == "anime":
            items = [e for e in items if e["kind"] == "anime"]
        elif scope == "convert":
            items = [e for e in items if e["kind"] == "convert"]
        elif scope == "downloader":
            items = [e for e in items if e["kind"] not in ("convert", "anime")]
        return jsonify(history=items)

    @app.delete("/api/history")
    def history_clear():
        try:
            with history_lock:
                write_history([])
        except OSError:
            abort(500, "Gagal menghapus riwayat")
        return jsonify(ok=True)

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
    )
    status = "cookies aktif" if cookies else "tanpa cookies"
    print(f"Scrapix web: http://localhost:{args.port}   (simpan ke {outdir}, {status})")
    app.run(host=args.host, port=args.port, threaded=True)
