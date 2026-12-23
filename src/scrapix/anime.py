from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from urllib.parse import quote, urljoin

import requests

from .downloader import ffmpeg_path

PROVIDER_LABEL = "Miruro (port ani-cli 5.2.4)"
BASE = "https://miruro.cx"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_SERVER_RE = re.compile(
    r'\{server:"([^"]+)",headers:\{([^}]*)\},embed:(?:"[^"]*"|null),streams:\[(.*?)\]\}',
    re.S,
)
_SUBTITLE_RE = re.compile(
    r'\{language:"((?:\\.|[^"])*)",label:"((?:\\.|[^"])*)",'
    r'file:"((?:\\.|[^"])*)",format:"vtt"(?:,default:(?:true|false))?\}'
)


class AnimeError(Exception):
    """User-facing anime provider error."""


def _js_string(raw: str) -> str:
    try:
        return json.loads(f'"{raw}"')
    except Exception:
        return raw.replace('\\"', '"').replace("\\\\", "\\")


def _request(url: str, *, params=None, headers=None, timeout: int = 20):
    h = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        h.update(headers)
    try:
        resp = requests.get(url, params=params, headers=h, timeout=timeout)
    except requests.RequestException as exc:
        raise AnimeError(f"Koneksi ke provider anime gagal: {exc}") from exc
    if resp.status_code >= 400:
        raise AnimeError(f"Provider anime error HTTP {resp.status_code}")
    if "<title>Just a moment" in resp.text[:2000]:
        raise AnimeError("Provider anime diblokir Cloudflare. Coba lagi nanti / update provider.")
    return resp


def _items_body(raw: str) -> str:
    start = raw.find("items:[")
    if start < 0:
        raise AnimeError("Format pencarian provider berubah (items tidak ditemukan).")
    end = raw.find("],entityItems:", start)
    if end < 0:
        raise AnimeError("Format pencarian provider berubah (akhir items tidak ditemukan).")
    return raw[start + len("items:["):end]


def _parse_search(raw: str) -> list[dict]:
    body = _items_body(raw)
    chunks = body.split('},{id:"')
    results: list[dict] = []
    for idx, chunk in enumerate(chunks):
        item = chunk if idx == 0 else '{id:"' + chunk
        id_m = re.match(r'^\{id:"([^"]+)"', item)
        if not id_m:
            continue
        title_start = item.find("title:{")
        title_block = ""
        if title_start >= 0:
            title_end = item.find("}", title_start)
            title_block = item[title_start:title_end]
        def field(name: str) -> str:
            m = re.search(name + r':"((?:\\.|[^"])*)"', title_block)
            return _js_string(m.group(1)).strip() if m else ""
        title = field("english") or field("romaji") or field("native") or "Untitled"
        cover_m = re.search(r'cover_url:"((?:\\.|[^"])*)"', item)
        anilist_m = re.search(r'anilist:\["([0-9]+)"\]', item)
        year_m = re.search(r'season_year:([0-9]{4})', item)
        fmt_m = re.search(r'format:"([^"]+)"', item)
        ep_m = re.search(r'episode_count:([0-9]+)', item)
        results.append({
            "id": id_m.group(1),
            "title": title,
            "anilist": int(anilist_m.group(1)) if anilist_m else None,
            "year": int(year_m.group(1)) if year_m else None,
            "format": fmt_m.group(1) if fmt_m else "",
            "episodes_count": int(ep_m.group(1)) if ep_m else None,
            "cover": _js_string(cover_m.group(1)) if cover_m else "",
        })
    return results


def search(query: str) -> list[dict]:
    query = (query or "").strip()
    if not query:
        raise AnimeError("Kata kunci pencarian kosong.")
    resp = _request(f"{BASE}/search", params={"q": query})
    results = _parse_search(resp.text)
    if not results:
        raise AnimeError("Anime tidak ditemukan.")
    return results


def _number_list(raw: str) -> list[str]:
    # SvelteKit serializes most episodes as object literals ({number:3}) but
    # hoists the first two as assignments (a.number=1;b.number=2).
    values = sorted({
        float(n) for n in re.findall(
            r"(?:[,{;]\s*number\s*:|\.number\s*=)\s*([0-9]+(?:\.[0-9]+)?)",
            raw,
        )
    })
    out = []
    for v in values:
        out.append(str(int(v)) if v.is_integer() else str(v))
    return out


def episodes(show: str) -> list[str]:
    show = (show or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,80}", show):
        raise AnimeError("ID anime tidak valid.")
    url = f"{BASE}/watch/{quote(show)}/x?ep=1"
    resp = _request(url)
    eps = _number_list(resp.text)
    if not eps:
        raise AnimeError("Episode belum dirilis atau format provider berubah.")
    return eps


def _subtitle_rank(sub: dict) -> tuple[int, int]:
    label = str(sub.get("label") or "").lower()
    language = str(sub.get("language") or "").lower()
    haystack = f"{language} {label}"
    if "indonesia" in haystack or language in ("id", "ind"):
        language_rank = 0
    elif "english" in haystack or language in ("en", "eng"):
        language_rank = 1
    else:
        language_rank = 2
    variant_rank = 1 if any(
        word in label for word in ("sign", "song", "forced", "only")
    ) else 0
    return language_rank, variant_rank


def _parse_subtitles(text: str) -> list[dict]:
    marker = "subtitles:["
    at = text.find(marker)
    if at < 0:
        return []
    start = at + len(marker)
    depth = 1
    in_string = False
    escaped = False
    end = -1
    for idx in range(start, len(text)):
        char = text[idx]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                end = idx
                break
    if end < 0:
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for language, label, raw_url in _SUBTITLE_RE.findall(text[start:end]):
        url = _js_string(raw_url)
        title = _js_string(label).strip() or "Subtitle"
        if not url or url in seen:
            continue
        seen.add(url)
        out.append({
            "language": _js_string(language).strip() or "en",
            "label": title,
            "url": url,
        })
        if len(out) >= 60:
            break
    return sorted(out, key=_subtitle_rank)


def _parse_tracks(raw: str) -> dict[str, list[dict]]:
    start = raw.find("tracks:[")
    if start < 0:
        raise AnimeError("Format stream provider berubah (tracks tidak ditemukan).")
    start += len("tracks:[")
    end = raw.find("],config:", start)
    if end < 0:
        end = raw.find("}],config:", start)
    if end < 0:
        raise AnimeError("Format stream provider berubah (akhir tracks tidak ditemukan).")
    body = raw[start:end]
    tracks: dict[str, list[dict]] = {}
    chunks = body.split('},{track:"')
    for idx, chunk in enumerate(chunks):
        fill = chunk.lstrip("{")
        if idx == 0:
            if not fill.startswith('track:"'):
                continue
            fill = fill[len('track:"'):]
        track_name = fill.split('"', 1)[0]
        if not track_name:
            continue
        sources: list[dict] = []
        providers_at = chunk.find("providers:[")
        if providers_at < 0:
            continue
        providers_body = chunk[providers_at + len("providers:["):]
        for provider_chunk in providers_body.split('{provider:"'):
            subtitles = _parse_subtitles(provider_chunk)
            for server, header_text, streams in _SERVER_RE.findall(provider_chunk):
                origin = re.search(r'Origin:"((?:\\.|[^"])*)"', header_text)
                referer = re.search(r'Referer:"((?:\\.|[^"])*)"', header_text)
                headers = {}
                if origin:
                    headers["Origin"] = _js_string(origin.group(1))
                if referer:
                    headers["Referer"] = _js_string(referer.group(1))
                for raw_url, fmt in re.findall(
                    r'\{url:"((?:\\.|[^"])*)",format:"([^"]+)"', streams
                ):
                    if fmt != "hls":
                        continue
                    sources.append({
                        "url": _js_string(raw_url),
                        "headers": headers,
                        "server": server,
                        "subtitles": subtitles,
                    })
        if sources:
            tracks.setdefault(track_name, []).extend(sources)
    if not tracks:
        raise AnimeError("Tidak ada stream HLS yang tersedia untuk episode ini.")
    return tracks


def resolve_stream(show: str, episode: str, mode: str = "sub") -> dict:
    show = (show or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,80}", show):
        raise AnimeError("ID anime tidak valid.")
    ep = str(episode).strip()
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", ep):
        raise AnimeError("Nomor episode tidak valid.")
    mode = (mode or "sub").lower()
    if mode not in ("sub", "dub"):
        mode = "sub"
    resp = _request(f"{BASE}/watch/{quote(show)}/x?ep={quote(ep)}")
    tracks = _parse_tracks(resp.text)
    if mode == "dub":
        candidates = [name for name in tracks if name.startswith("dub")]
    else:
        candidates = [name for name in ("ssub", "sub") if name in tracks]
        if not candidates:
            candidates = [name for name in tracks if "sub" in name]
    if not candidates:
        raise AnimeError(f"Server {mode} tidak tersedia untuk episode ini.")
    last_error = "tidak ada mirror yang merespons"
    for track in candidates:
        for source in tracks[track]:
            headers = dict(source["headers"])
            full_headers = {"User-Agent": UA}
            full_headers.update(headers)
            try:
                test = requests.get(
                    source["url"], headers=full_headers, timeout=15
                )
            except requests.RequestException as exc:
                last_error = str(exc)
                continue
            if test.status_code == 200 and "#EXTM3U" in test.text[:200]:
                return {
                    "url": source["url"],
                    "headers": headers,
                    "track": track,
                    "server": source["server"],
                    "subtitles": source.get("subtitles", []),
                }
            last_error = f"HTTP {test.status_code}"
    raise AnimeError(f"Semua mirror stream gagal diakses ({last_error}).")


def _ass_time_ms(raw: str) -> int | None:
    match = re.fullmatch(r"\s*(\d{1,3}):(\d{2}):(\d{2})[.:](\d{1,2})\s*", raw or "")
    if not match:
        return None
    hours, minutes, seconds, fraction = match.groups()
    millis = int(fraction.ljust(3, "0")[:3])
    return (((int(hours) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + millis)


def _vtt_timestamp(ms: int) -> str:
    ms = max(0, int(round(ms)))
    hours, ms = divmod(ms, 3600000)
    minutes, ms = divmod(ms, 60000)
    seconds, millis = divmod(ms, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def _ass_clean_text(raw: str) -> str:
    out: list[str] = []
    drawing = False
    pos = 0
    for match in re.finditer(r"\{([^}]*)\}", raw):
        chunk = raw[pos:match.start()]
        if not drawing:
            out.append(chunk)
        tags = match.group(1)
        for draw in re.finditer(r"\\p(\d+)", tags):
            drawing = int(draw.group(1)) > 0
        pos = match.end()
    tail = raw[pos:]
    if not drawing:
        out.append(tail)
    text = "".join(out)
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return text.strip()


def _ass_to_vtt(text: str) -> str:
    section = ""
    fields: list[str] = []
    cues: list[tuple[int, int, str]] = []
    default_fields = [
        "layer", "start", "end", "style", "name",
        "marginl", "marginr", "marginv", "effect", "text",
    ]
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped.lower()
            continue
        if section != "[events]":
            continue
        lower = stripped.lower()
        if lower.startswith("format:"):
            fields = [part.strip().lower() for part in stripped.split(":", 1)[1].split(",")]
            continue
        if not lower.startswith("dialogue:"):
            continue
        columns = fields or default_fields
        if "start" not in columns or "end" not in columns or "text" not in columns:
            columns = default_fields
        payload = stripped.split(":", 1)[1].lstrip()
        parts = payload.split(",", len(columns) - 1)
        if len(parts) < len(columns):
            continue
        row = dict(zip(columns, parts))
        start = _ass_time_ms(row.get("start", ""))
        end = _ass_time_ms(row.get("end", ""))
        cue_text = _ass_clean_text(row.get("text", ""))
        if start is None or end is None or end <= start or not cue_text:
            continue
        cues.append((start, end, cue_text))
    if not cues:
        return ""
    cues.sort(key=lambda cue: cue[0])
    blocks = ["WEBVTT", ""]
    for start, end, cue_text in cues:
        blocks.append(f"{_vtt_timestamp(start)} --> {_vtt_timestamp(end)}")
        blocks.append(cue_text)
        blocks.append("")
    return "\n".join(blocks) + "\n"


def subtitle_as_vtt(raw: str) -> str:
    """Normalize provider subtitle text (WebVTT, SRT or ASS/SSA) to WebVTT."""
    text = (raw or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    if text.startswith("WEBVTT"):
        return text + "\n"
    lower = text.lower()
    if "[events]" in lower and "dialogue:" in lower:
        return _ass_to_vtt(text)
    if "[script info]" in lower[:300]:
        return ""
    srt_time = (
        r"^(\d{1,3}:\d{2}:\d{2})[,.](\d{3})"
        r"(\s+-->\s+\d{1,3}:\d{2}:\d{2})[,.](\d{3})"
    )
    converted, count = re.subn(srt_time, r"\1.\2\3.\4", text, flags=re.M)
    if count == 0:
        return ""
    return "WEBVTT\n\n" + converted + "\n"


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", name or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned or "anime")[:100]


def _unique_path(dest_dir: Path, filename: str) -> Path:
    target = dest_dir / filename
    stem, suffix = target.stem, target.suffix
    n = 1
    while target.exists():
        target = dest_dir / f"{stem} ({n}){suffix}"
        n += 1
    return target


def download_episode(stream: dict, outdir: Path, title: str) -> Path:
    ffmpeg = ffmpeg_path()
    if not ffmpeg:
        raise AnimeError("Download anime butuh ffmpeg.")
    outdir.mkdir(parents=True, exist_ok=True)
    target = _unique_path(outdir, f"{_safe_filename(title)}.mp4")
    headers = stream.get("headers") or {}
    header_lines = [
        f"{key}: {headers[key]}"
        for key in ("Origin", "Referer")
        if headers.get(key)
    ]
    base = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-user_agent", UA]
    if header_lines:
        base += ["-headers", "\r\n".join(header_lines) + "\r\n"]
    # Miruro HLS segments use .jpg/.png extensions; FFmpeg 9 rejects unknown extensions.
    input_with_picky = base + ["-extension_picky", "0", "-i", stream["url"], "-c", "copy"]
    input_plain = base + ["-i", stream["url"], "-c", "copy"]
    variants = [
        input_with_picky + ["-bsf:a", "aac_adtstoasc", "-movflags", "+faststart", str(target)],
        input_with_picky + ["-movflags", "+faststart", str(target)],
        input_plain + ["-bsf:a", "aac_adtstoasc", "-movflags", "+faststart", str(target)],
        input_plain + ["-movflags", "+faststart", str(target)],
    ]
    last_error = "unknown"
    for cmd in variants:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        except (OSError, subprocess.SubprocessError) as exc:
            last_error = str(exc)
            break
        if proc.returncode == 0 and target.is_file() and target.stat().st_size > 0:
            return target
        detail = (proc.stderr or "").strip().splitlines()
        last_error = detail[-1] if detail else f"kode {proc.returncode}"
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass
    raise AnimeError(f"Gagal mengunduh episode anime: {last_error[:240]}")
