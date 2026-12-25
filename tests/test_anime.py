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


HOME_HTML = (
    '<script>resolve(1, () => (function(a,b){'
    'b.romaji="Latest Show";b.english="Latest Show EN";b.native=null;'
    'return [{sub:[{animeId:"latest1",title:b,coverUrl:"https://x.test/l1.jpg",'
    'format:"TV",seasonYear:2026,episode:5,episodeCount:12,track:"sub",airingAt:1},'
    '{animeId:"latest2",title:{romaji:"Romaji 2",english:"Second Latest"},'
    'coverUrl:"https://x.test/l2.jpg",format:"ONA",seasonYear:2025,episode:1,'
    'episodeCount:1,track:"sub",airingAt:2}]}]})</script>'
    '<script>resolve(2, () => [{airing:['
    '{id:"air1",title:{romaji:"Air One",english:"Airing One"},'
    'cover_url:"https://x.test/a1.jpg",format:"TV",episode_count:24,'
    'season_year:2026,average_score:87,status:"RELEASING",description:"Desc one"},'
    '{id:"air2",title:{romaji:"Air Two",native:"Air Two JP"},'
    'cover_url:"https://x.test/a2.jpg",format:"MOVIE",episode_count:null,'
    'season_year:2025,status:"FINISHED",description:null}],'
    'upcoming:[{id:"up1",title:{romaji:"Up One",english:"Upcoming One"},'
    'cover_url:"https://x.test/u1.jpg",format:"TV",episode_count:12,'
    'season_year:2027,status:"NOT_YET_RELEASED",description:"Soon"}]}]})</script>'
)


def test_parse_home_sections_and_latest_titles():
    data = anime._parse_home(HOME_HTML)
    assert data["provider"].startswith("Miruro")
    assert [s["id"] for s in data["sections"]] == ["trending", "latest", "upcoming"]
    trending = data["sections"][0]["items"]
    assert trending[0]["title"] == "Airing One"
    assert trending[0]["score"] == 87.0
    assert trending[0]["episodes_count"] == 24
    assert trending[1]["title"] == "Air Two"
    latest = data["sections"][1]["items"]
    assert latest[0]["title"] == "Latest Show EN"
    assert latest[0]["episode"] == 5 and latest[0]["episodes_count"] == 12
    assert latest[1]["title"] == "Second Latest"
    upcoming = data["sections"][2]["items"]
    assert upcoming[0]["title"] == "Upcoming One" and upcoming[0]["year"] == 2027


def _large_home_html():
    latest = ",".join(
        f'{{animeId:"latest{i}",title:{{romaji:"Latest {i}"}},'
        f'coverUrl:"https://x.test/l{i}.jpg",format:"TV",seasonYear:2026,'
        f'episode:{i},episodeCount:30,track:"sub",airingAt:{i}}}'
        for i in range(1, 31)
    )
    airing = ",".join(
        f'{{id:"air{i}",title:{{romaji:"Air {i}",english:"Airing {i}"}},'
        f'cover_url:"https://x.test/a{i}.jpg",format:"TV",episode_count:24,'
        f'season_year:2026,average_score:{80 + (i % 10)},status:"RELEASING",'
        f'description:"Desc {i}"}}'
        for i in range(1, 15)
    )
    upcoming = ",".join(
        f'{{id:"up{i}",title:{{romaji:"Up {i}",english:"Upcoming {i}"}},'
        f'cover_url:"https://x.test/u{i}.jpg",format:"TV",episode_count:12,'
        f'season_year:2027,status:"NOT_YET_RELEASED",description:"Soon {i}"}}'
        for i in range(1, 14)
    )
    return (
        '<script>resolve(1, () => (function(a,b){'
        'b.romaji="Latest Show";b.english="Latest Show EN";b.native=null;'
        f'return [{{sub:[{latest}]}}]}})'
        '</script>'
        '<script>resolve(2, () => [{airing:['
        f'{airing}],'
        f'upcoming:[{upcoming}]'
        '}])</script>'
    )


def test_parse_home_does_not_truncate_sections():
    data = anime._parse_home(_large_home_html())
    assert [s["id"] for s in data["sections"]] == ["trending", "latest", "upcoming"]
    by_id = {s["id"]: s["items"] for s in data["sections"]}
    assert len(by_id["trending"]) == 14
    assert len(by_id["latest"]) == 30
    assert len(by_id["upcoming"]) == 13
    assert len(data["spotlight"]) == 5
    assert [item["id"] for item in data["spotlight"]] == [
        f"air{i}" for i in range(1, 6)
    ]
