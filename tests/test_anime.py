from scrapix import anime

SEARCH_HTML = (
    'prefix items:[{id:"abc123",external_ids:{mal:["20"],anilist:["20"]},'
    'title:{romaji:"NARUTO",english:"Naruto",native:"NARUTO"},format:"TV",'
    'season_year:2002,episode_count:220,cover_url:"https://x.test/cov.jpg"}'
    '],entityItems:[],nextCursor:"x"'
)

TRACKS_HTML = (
    'var a=1;tracks:[{track:"ssub",providers:[{provider:"sun",servers:['
    '{server:"srv1",headers:{Origin:"https://cdn.test",Referer:"https://cdn.test/"},'
    'embed:null,streams:[{url:"https://cdn.test/master.m3u8",format:"hls",quality:null}]}'
    '],subtitles:[{language:"en",label:"English",'
    'file:"https://cdn.test/sub.srt",format:"vtt",default:true}],'
    'thumbnails:{vtt:null,sprite:null},downloads:[]}'
    ']},{track:"dub",providers:[{provider:"sun",servers:['
    '{server:"srv2",headers:{Origin:"https://cdn.test",Referer:"https://cdn.test/"},'
    'embed:null,streams:[{url:"https://cdn.test/dub.m3u8",format:"hls",quality:null}]}'
    ']}]}],config:{sun:{capabilities:{}}}'
)


class FakeResponse:
    def __init__(self, text, status=200):
        self.text = text
        self.status_code = status


def test_parse_search():
    results = anime._parse_search(SEARCH_HTML)
    assert results == [{
        "id": "abc123",
        "title": "Naruto",
        "anilist": 20,
        "year": 2002,
        "format": "TV",
        "episodes_count": 220,
        "cover": "https://x.test/cov.jpg",
    }]


def test_parse_tracks():
    tracks = anime._parse_tracks(TRACKS_HTML)
    assert list(tracks) == ["ssub", "dub"]
    assert tracks["ssub"][0]["url"] == "https://cdn.test/master.m3u8"
    assert tracks["ssub"][0]["headers"]["Origin"] == "https://cdn.test"
    assert tracks["ssub"][0]["subtitles"] == [{
        "language": "en",
        "label": "English",
        "url": "https://cdn.test/sub.srt",
    }]
    assert tracks["dub"][0]["url"] == "https://cdn.test/dub.m3u8"
    assert tracks["dub"][0]["subtitles"] == []


def test_resolve_stream_prefers_sub_and_checks_playlist(monkeypatch):
    def fake_request(url, **kwargs):
        if "/watch/" in url:
            return FakeResponse(TRACKS_HTML)
        raise AssertionError(url)

    checked = []

    def fake_get(url, **kwargs):
        checked.append((url, kwargs.get("headers")))
        return FakeResponse("#EXTM3U\n#EXT-X-VERSION:3\n")

    monkeypatch.setattr(anime, "_request", fake_request)
    monkeypatch.setattr(anime.requests, "get", fake_get)
    stream = anime.resolve_stream("abc123", "1", "sub")
    assert stream["url"] == "https://cdn.test/master.m3u8"
    assert stream["track"] == "ssub" and stream["server"] == "srv1"
    assert checked[0][1]["Referer"] == "https://cdn.test/"
    assert stream["subtitles"][0]["label"] == "English"

    dub = anime.resolve_stream("abc123", "1", "dub")
    assert dub["url"] == "https://cdn.test/dub.m3u8" and dub["track"] == "dub"


def test_episodes_parsing(monkeypatch):
    monkeypatch.setattr(
        anime, "_request",
        lambda url, **kw: FakeResponse(
            '{number:1},{number:2},{number:2},{id:"x",number:3}'
        ),
    )
    assert anime.episodes("abc123") == ["1", "2", "3"]


def test_subtitle_as_vtt():
    srt = "\ufeff1\r\n00:00:01,000 --> 00:00:02,500\r\nHalo\r\n"
    assert anime.subtitle_as_vtt(srt) == (
        "WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.500\nHalo\n"
    )
    vtt = "WEBVTT\n\n00:00.000 --> 00:01.000\nHalo\n"
    assert anime.subtitle_as_vtt(vtt) == vtt
    assert anime.subtitle_as_vtt("<html>403 Forbidden</html>") == ""
    assert anime.subtitle_as_vtt("[Script Info]\nTitle: x") == ""


def test_episodes_parsing_sveltekit_assignments(monkeypatch):
    html = (
        'x;__sveltekit.resolve(4, () => (function(a,b){'
        'a.id="1";a.number=1;a.title="x";'
        'b.id="2";b.number = 2;b.title="y";'
        'return [{episodes:[a,b,{id:"3",number:3,title:"z"},'
        '{id:"3.5",number:3.5,title:"sp"}]}]}))'
    )
    monkeypatch.setattr(
        anime, "_request", lambda url, **kw: FakeResponse(html)
    )
    assert anime.episodes("abc123") == ["1", "2", "3", "3.5"]


ASS_SAMPLE = """[Script Info]
Title: Test
ScriptType: v4.00+

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:14.97,0:00:17.54,Default,,0,0,0,,{\\i1}Hello, world{\\i0}\\Nsecond line
Comment: 0,0:00:18.00,0:00:19.00,Default,,0,0,0,,ignored
Dialogue: 0,0:00:20.5,0:00:22.05,Default,,0,0,0,,A\\hB & <ok>
"""


def test_subtitle_as_vtt_converts_ass():
    vtt = anime.subtitle_as_vtt(ASS_SAMPLE)
    assert vtt.startswith("WEBVTT\n\n")
    assert "00:00:14.970 --> 00:00:17.540\nHello, world\nsecond line" in vtt
    assert "00:00:20.500 --> 00:00:22.050\nA B &amp; &lt;ok&gt;" in vtt
    assert "ignored" not in vtt
    assert "\\i1" not in vtt


def test_parse_subtitles_prefers_indonesian_and_english():
    html = (
        'subtitles:['
        '{language:"ar",label:"Arabic",file:"https://cdn.test/ar.ass",format:"vtt",default:false},'
        '{language:"en",label:"English (Only Song & Signs)",file:"https://cdn.test/signs.vtt",format:"vtt",default:false},'
        '{language:"en",label:"English",file:"https://cdn.test/en.vtt",format:"vtt",default:false},'
        '{language:"id",label:"Indonesian",file:"https://cdn.test/id.vtt",format:"vtt",default:false}'
        '],downloads:[]'
    )
    subs = anime._parse_subtitles(html)
    assert [s["label"] for s in subs] == [
        "Indonesian",
        "English",
        "English (Only Song & Signs)",
        "Arabic",
    ]
