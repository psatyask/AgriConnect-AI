"""The news ticker's feed reader, tested with sample feeds (no network)."""
import pytest

from app import news

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>USDA</title>
<item><title>USDA announces program sign-up</title><link>https://www.usda.gov/a</link><pubDate>Thu, 03 Dec 2026 15:00:00 +0000</pubDate></item>
<item><title>Older release</title><link>https://www.usda.gov/b</link><pubDate>Mon, 30 Nov 2026 12:00:00 -0600</pubDate></item>
<item><title>Bad link</title><link>javascript:alert(1)</link><pubDate>Fri, 04 Dec 2026 10:00:00 +0000</pubDate></item>
<item><title></title><link>https://www.usda.gov/empty</link></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>x</title>
<entry><title>Atom headline</title><link href="https://example.org/x"/><updated>2026-12-02T09:30:00Z</updated></entry></feed>"""


@pytest.fixture(autouse=True)
def clean_cache():
    news._cache.clear()
    yield
    news._cache.clear()


def test_rss_headlines_are_read_with_dates_and_unsafe_or_empty_items_dropped():
    got = news.parse_feed(RSS, "USDA")
    assert [g["title"] for g in got] == ["USDA announces program sign-up", "Older release"]
    assert got[0]["published"] == "2026-12-03T15:00:00+00:00" and got[1]["published"] == "2026-11-30T18:00:00+00:00"   # offsets are converted to UTC
    assert got[0]["source"] == "USDA" and got[0]["url"] == "https://www.usda.gov/a"


def test_atom_headlines_are_read_too():
    assert news.parse_feed(ATOM, "X") == [{"title": "Atom headline", "source": "X", "url": "https://example.org/x", "published": "2026-12-02T09:30:00+00:00"}]


def test_headlines_are_newest_first_cached_and_the_feed_is_not_asked_again_while_fresh(monkeypatch):
    calls = []
    monkeypatch.setattr(news, "_fetch", lambda s, u: calls.append(u) or news.parse_feed(RSS, s))
    first = news.headlines("US", now=1000.0)
    assert first[0]["title"] == "USDA announces program sign-up" and len(calls) == 1
    assert news.headlines("US", now=1000.0 + 600) == first and len(calls) == 1               # 10 minutes later: from cache
    news.headlines("US", now=1000.0 + news.FRESH_SECONDS + 1)
    assert len(calls) == 2                                                                  # stale: asked again


def test_when_the_feed_goes_down_the_last_headlines_are_kept_for_a_day_then_dropped(monkeypatch):
    monkeypatch.setattr(news, "_fetch", lambda s, u: news.parse_feed(RSS, s))
    good = news.headlines("US", now=0.0)

    def down(s, u):
        raise RuntimeError("503")
    monkeypatch.setattr(news, "_fetch", down)
    assert news.headlines("US", now=news.FRESH_SECONDS + 5) == good                        # feed down: serve what we had
    assert news.headlines("US", now=news.KEEP_SECONDS + 5) == []                           # too old to show as news


def test_a_country_without_a_feed_and_a_feed_that_never_worked_give_no_headlines(monkeypatch):
    assert news.headlines("IN") == []

    def down(s, u):
        raise RuntimeError("blocked")
    monkeypatch.setattr(news, "_fetch", down)
    assert news.headlines("US") == []


def test_the_endpoint_is_public_and_returns_the_items(client, monkeypatch):
    monkeypatch.setattr(news, "_fetch", lambda s, u: news.parse_feed(RSS, s))
    r = client.get("/api/news?country=us")
    assert r.status_code == 200 and r.json()["items"][0]["url"] == "https://www.usda.gov/a"
    assert client.get("/api/news?country=IN").json() == {"items": []}
