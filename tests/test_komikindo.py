import pytest

from scrapix import comic_komikindo as ki
from scrapix.comic_base import ComicError


def card(slug: str, title: str, kind: str = "Manhwa", chapter: str = "Ch. 12") -> str:
    return f'''
<article itemscope class="k3-card k3-archive" data-kind="{kind}" data-manga="1">
  <a class="k3-picture" href="https://komikindo.sh/komik/{slug}/" title="Komik {title}">
    <div class="k3-pic">
      <img src="https://komikindo.sh/wp-content/uploads/{slug}.jpg" alt="Komik {title}">
    </div>
    <span class="k3-score">9.2</span>
  </a>
  <div class="k3-copy">
    <h3 itemprop="name"><a itemprop="url" href="https://komikindo.sh/komik/{slug}/" title="Komik {title}">{title}</a></h3>
    <div class="k3-by"><a class="k3-ch" href="#">{chapter}</a></div>
    <small class="k3-kind">Ongoing · Warna</small>
  </div>
</article>'''


DETAIL = '''
<div class="ks-profile">
  <div class="ks-cover">
    <div class="ks-volume"><img src="https://komikindo.sh/wp-content/uploads/cover.jpg" alt="Komik Solo Leveling"></div>
  </div>
  <div class="ks-identity">
    <div class="ks-kicker"><a href="https://komikindo.sh/manhwa/">Manhwa</a><span class="ks-status">Berjalan</span></div>
    <h1 id="ks-series-title" class="entry-title">Komik Solo Leveling</h1>
    <p class="ks-credits">Chugong × REDICE Studio</p>
    <div class="ks-genres"><a href="#" title="Action">Action</a><a href="#" title="Fantasy">Fantasy</a></div>
  </div>
  <div class="ks-intro"><p>Sinopsis Solo Leveling <a href="#sinopsis">Selengkapnya</a></p></div>
  <div class="ks-actions"></div>
</div>
<div id="chapter_list">
  <ul>
    <li><span class="lchx"><a href="https://komikindo.sh/solo-leveling-chapter-2/" title="Ch 2">Chapter 2</a></span></li>
    <li><span class="lchx"><a href="https://komikindo.sh/solo-leveling-chapter-1-2/" title="Ch 1.2">Chapter 1.2</a></span></li>
    <li><span class="lchx"><a href="https://komikindo.sh/solo-leveling-chapter-1-1/" title="Ch 1.1">Chapter 1.1</a></span></li>
    <li><span class="lchx"><a href="https://komikindo.sh/solo-leveling-chapter-2/" title="dup">Chapter 2</a></span></li>
  </ul>
</div>
'''

CHAPTER = '''
<div class="chapter-content">
  <img src="https://bukansiapasiapa.lol/media/p1.jpg?x=1&#038;y=2" alt="Solo Leveling Chapter 1 — halaman 1">
  <img src="https://cdn.test/p2.jpg" alt="Solo Leveling Chapter 1 — halaman 2">
  <img src="https://cdn.test/ad.jpg" alt="Banner">
</div>
'''


def test_komikindo_search_and_cards(monkeypatch):
    ki._detail_cache.clear()
    seen = []

    def fake_get(path, params=None, timeout=20):
        seen.append((path, dict(params or {})))
        if params and params.get("s") == "solo":
            return card("solo-leveling", "Solo Leveling", "Manhwa") + card("solo-manga", "Solo Manga", "Manga")
        if path == "/manhwa/":
            return card("solo-leveling", "Solo Leveling", "Manhwa")
        return card("solo-leveling", "Solo Leveling", "Manhwa")

    monkeypatch.setattr(ki, "_get", fake_get)
    results = ki.search("solo")
    assert len(results) == 2
    item = results[0]
    assert item["id"] == "solo-leveling" and item["title"] == "Solo Leveling"
    assert item["kind"] == "manhwa" and item["kind_label"] == "Manhwa"
    assert item["status"] == "ongoing" and item["last_chapter"] == "12"
    assert item["score"] == 9.2
    assert item["cover"] == "https://komikindo.sh/wp-content/uploads/solo-leveling.jpg"
    assert item["languages"] == ["id"]
    assert seen[-1] == ("/", {"s": "solo"})

    filtered = ki.search("solo", "manhwa")
    assert [x["id"] for x in filtered] == ["solo-leveling"]
    assert ("/", {"s": "solo"}) in seen
    with pytest.raises(ComicError, match="Kategori"):
        ki.search("solo", "bad")

    only_kind = ki.search("", "manhwa")
    assert only_kind and only_kind[0]["id"] == "solo-leveling"
    assert seen[-1] == ("/manhwa/", {})


def test_komikindo_home_sections(monkeypatch):
    def fake_get(path, params=None, timeout=20):
        if path == "/daftar-manga/" and (params or {}).get("order") == "update":
            return card("new-one", "New One", "Manga")
        if path == "/manga/":
            return card("manga-one", "Manga One", "Manga")
        if path == "/manhwa/":
            return card("manhwa-one", "Manhwa One", "Manhwa")
        return card("solo-leveling", "Solo Leveling", "Manhwa")

    monkeypatch.setattr(ki, "_get", fake_get)
    home = ki.home()
    assert home["provider"] == "KomikIndo"
    assert home["spotlight"][0]["id"] == "solo-leveling"
    sections = {s["id"]: s for s in home["sections"]}
    assert set(sections) == {"trending", "latest", "manhwa", "manga"}
    assert sections["latest"]["items"][0]["id"] == "new-one"
    assert sections["manhwa"]["items"][0]["id"] == "manhwa-one"


def test_komikindo_detail_chapters_and_pages(monkeypatch):
    ki._detail_cache.clear()
    seen = []

    def fake_get(path, params=None, timeout=20):
        seen.append(path)
        if path == "/komik/solo-leveling/":
            return DETAIL
        if path == "/solo-leveling-chapter-1-1/":
            return CHAPTER
        raise AssertionError(path)

    monkeypatch.setattr(ki, "_get", fake_get)
    detail = ki.detail("solo-leveling")
    assert detail["title"] == "Solo Leveling"
    assert detail["kind"] == "manhwa" and detail["status"] == "ongoing"
    assert detail["cover"] == "https://komikindo.sh/wp-content/uploads/cover.jpg"
    assert detail["authors"] == ["Chugong", "REDICE Studio"]
    assert detail["tags"] == ["Action", "Fantasy"]
    assert detail["description"].startswith("Sinopsis Solo Leveling")
    assert "Selengkapnya" not in detail["description"]
    assert detail["last_chapter"] == "2"

    data = ki.chapters("solo-leveling")
    assert data["language"] == "id" and data["requested_language"] == "id"
    assert [c["chapter"] for c in data["chapters"]] == ["1.1", "1.2", "2"]
    assert data["chapters"][0]["id"] == "solo-leveling-chapter-1-1"
    assert seen.count("/komik/solo-leveling/") == 1  # detail cache hit

    pages = ki.chapter_pages("solo-leveling-chapter-1-1")
    assert pages["pages"] == [
        "https://bukansiapasiapa.lol/media/p1.jpg?x=1&y=2",
        "https://cdn.test/p2.jpg",
    ]
    assert pages["headers"]["Referer"] == "https://komikindo.sh/"

    with pytest.raises(ComicError, match="ID komik tidak valid"):
        ki.detail("../bad")
    with pytest.raises(ComicError, match="ID chapter tidak valid"):
        ki.chapter_pages("../bad")


def test_komikindo_missing_pages_and_cloudflare(monkeypatch):
    with monkeypatch.context() as scoped:
        scoped.setattr(ki, "_get", lambda path, params=None, timeout=20: DETAIL)
        with pytest.raises(ComicError, match="tidak punya gambar"):
            ki.chapter_pages("solo-leveling-chapter-1")

    class FakeResp:
        status_code = 503
        text = "<html><title>Just a moment...</title></html>"
        encoding = "utf-8"

    monkeypatch.setattr(ki.requests, "get", lambda *a, **k: FakeResp())
    with pytest.raises(ComicError, match="Cloudflare"):
        ki._get("/")
