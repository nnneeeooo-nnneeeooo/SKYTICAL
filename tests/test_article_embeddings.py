import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

import article_embeddings as embeddings


def article(article_id, title, article_format="full"):
    return {
        "id": article_id,
        "article_format": article_format,
        "available_languages": ["zh"],
        "zh": {"title": title, "summary": "公開摘要"},
    }


def test_embedding_refresh_resumes_from_cache_and_keeps_out_of_scope_articles_hidden(tmp_path, monkeypatch):
    cache = tmp_path / "vectors.json"
    articles = [article("zh", "台灣虎航增班"),
                article("en", "Tigerair Taiwan adds flights"),
                article("radar", "Radar system testing"),
                article("roundup", "航空產業彙整", "roundup")]
    vector = [1, *([0] * (embeddings.DIMENSIONS - 1))]
    unrelated = [0, 1, *([0] * (embeddings.DIMENSIONS - 2))]

    def reply(values):
        return Mock(status_code=200, json=Mock(return_value={"embedding": {"values": values}}))

    responses = [reply(vector), reply(vector), Mock(status_code=429)]
    session = Mock(headers={})
    session.post.side_effect = responses
    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = session
    monkeypatch.setattr(embeddings.requests, "Session", session_factory)
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")

    expected = {"zh": ["en"], "en": ["zh"]}
    assert embeddings.related_articles(articles, refresh=True, cache_path=cache) == expected
    assert session.post.call_count == 3
    assert session.headers["x-goog-api-key"] == "not-a-real-key"
    assert session.post.call_args_list[0].kwargs["json"]["outputDimensionality"] == embeddings.DIMENSIONS
    assert "not-a-real-key" not in cache.read_text(encoding="utf-8")
    assert len(json.loads(cache.read_text(encoding="utf-8"))["entries"]) == 2

    assert embeddings.related_articles(articles, cache_path=cache) == expected
    assert session.post.call_count == 3
    session.post.side_effect = [reply(unrelated)]
    assert embeddings.related_articles(articles, refresh=True, cache_path=cache) == expected
    assert session.post.call_count == 4

    articles[1]["zh"]["title"] = "Updated story title"
    assert embeddings.related_articles(articles, cache_path=cache) == {}
    assert session.post.call_count == 4


def test_headline_overlap_needs_a_shared_entity():
    from datetime import datetime

    def story(key, title):
        return {"id": key, "article_format": "full", "cat": "military",
                "airline_entities": [], "news_dt": datetime(2026, 12, 1),
                "en": {"title": title}}

    stories = [story("one", "Taiwan buys drone parts for a billion"),
               story("two", "US reviews billion in F-35 parts"),
               story("three", "A350 inspection of engine parts"),
               story("four", "A350 engine parts shortage")]
    results = embeddings.rank_coverage(stories, {})
    assert results["one"] == []
    assert results["three"] == ["four"]
    for designator in ("E195-E2", "CE-25A", "ATR-72", "777X"):
        stories = [story("first", f"{designator} delivery scheduled"),
                   story("second", f"Another {designator} delivery completed")]
        assert embeddings.rank_coverage(stories, {})["first"] == ["second"]
