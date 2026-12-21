"""Small synthetic publication including encoded paths and legacy redirects."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from site_integrity import check


def test_links_and_indexes(tmp_path):
    (tmp_path / "en").mkdir()
    (tmp_path / "news").mkdir()
    (tmp_path / "news/index.html").write_text('<p id="正文">正文</p>')
    (tmp_path / "index.html").write_text('<a href="news/#%E6%AD%A3%E6%96%87">news</a>')
    (tmp_path / "legacy.html").write_text('<meta http-equiv="refresh" content="0;url=/base/news/">')
    (tmp_path / "search-index.json").write_text('{"items":[{"url":{"zh":"/base/news/"}}]}')
    for path in ("sitemap.xml", "news-sitemap.xml", "feed.xml", "en/feed.xml"):
        (tmp_path / path).write_text('<root><loc>https://skytical.tech/base/news/</loc></root>')
    topic_feed = tmp_path / "en/topics/flight-safety/feed.xml"
    topic_feed.parent.mkdir(parents=True)
    topic_feed.write_text('<rss><channel><item><link>/base/news/</link></item></channel></rss>')
    assert not check(tmp_path, base="/base")
    old = tmp_path / "previous.xml"
    old.write_text("<root><loc>https://skytical.tech/base/gone/</loc></root>")
    assert check(tmp_path, base="/base", previous=old)
    assert not check(tmp_path, base="/base", previous=old, retired={"/base/gone/": "合法撤稿"})
    with pytest.raises(ValueError):
        check(tmp_path, previous=old, retired={"/base/gone/": ""})
    (tmp_path / "news/index.html").write_text('<meta name="robots" content="noindex">')
    (tmp_path / "legacy.html").write_text('<meta http-equiv="refresh" content="0;url=legacy.html">')
    (tmp_path / "index.html").write_text('<a href="news/#bad">link</a><img src="BAD.jpg">')
    errors = check(tmp_path, base="/base")
    assert ("/index.html", "missing /BAD.jpg") in errors
    assert ("/index.html", "missing anchor /news/index.html#bad") in errors
    assert ("/legacy.html", "unindexable or chained target /legacy.html") in errors
    assert ("/sitemap.xml", "unindexable or chained target /news/index.html") in errors
    assert ("/en/topics/flight-safety/feed.xml", "unindexable or chained target /news/index.html") in errors
    (tmp_path / "news/index.html").unlink()
    assert check(tmp_path, quick=True, base="/base")[("/search-index.json", "missing /news/index.html")]
