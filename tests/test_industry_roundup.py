"""Routine industry routing and verified daily compilation regressions."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

import build  # noqa: E402
import industry_roundup  # noqa: E402
from editorial_policy import publication_route  # noqa: E402


def group(title: str, summary: str = "", number: int = 1) -> dict:
    return {"id": f"g-{number}", "items": [{
        "title": title, "summary": summary,
        "url": f"https://example.com/{number}",
    }]}


def article(number: int) -> dict:
    url = f"https://example.com/{number}"
    return {
        "id": f"a-example-{number}",
        "sourcePublishedUtc": "2026-10-27T12:00Z",
        "zh": {"title": f"事件{number}", "summary": f"事件{number}摘要",
               "body": [f"第{number}起事件的經查證內容。"]},
        "en": {"title": f"Event {number}", "summary": f"Event {number} summary",
               "body": [f"Verified account of event {number}."]},
        "sources": [{"name": "Example", "url": url}],
        "facts": [{"factId": "F1", "claim": f"Event {number}",
                   "sourceQuote": f"Event {number}", "sourceUrl": url,
                   "evidenceScope": "source", "archiveEventId": None,
                   "archiveContext": False}],
    }


def test_owner_examples_and_urgent_overrides() -> None:
    routine = [
        group("Electra EL2 makes fixed-wing landing at Manhattan heliport",
              "The prototype aircraft completed a demonstration"),
        group("Life Flight Network orders five Airbus H135 helicopters",
              "Five helicopters were ordered"),
        group("SITA to acquire CAE airline operations software business"),
        group("Boeing subsidiary Spirit Defense joins production of General Atomics FQ-42"),
        group("Hynaero and Leonardo sign MOU to develop amphibious firefighting aircraft"),
        group("EASA provides complete Easy Access Rules publication history in XML"),
        group("Gulfstream deliveries rise as General Dynamics aerospace profit climbs 19%"),
        group("Maxwell unveils hybrid amphibious aircraft concept for cargo flights"),
    ]
    assert all(publication_route(item).route == "industry_roundup"
               for item in routine)
    for title in (
            "Airliner crash at airport",
            "FAA grounds all Boeing 737 aircraft",
            "FAA issues safety alert after software partnership incident",
            "EVA Air orders five H135 helicopters for Taiwan operations",
            "Airline announces new route to Paris"):
        assert publication_route(group(title)).route == "standalone", title
    assert publication_route(group("Airbus receives order for 80 helicopters")).route == "standalone"


def test_queue_deduplication_and_daily_compilation() -> None:
    now = datetime(2026, 10, 27, 15, 45, tzinfo=timezone.utc)
    state = {"lastEdition": "", "items": []}
    assert industry_roundup.add(state, article(1), now,
                                reason="routine_demo", event_key="event-one")
    assert not industry_roundup.add(state, article(1), now)
    assert not industry_roundup.add(state, article(9), now,
                                    event_key="event-one")
    assert state["items"][0]["routeReason"] == "routine_demo"
    assert industry_roundup.has_group(state, group("same source", number=1))
    assert industry_roundup.has_group(
        state, {"eventKey": "event-one", "items": []})
    assert industry_roundup.compile_due(state, now, []) is None
    assert state["items"], "one routine item is held, not published alone"
    assert industry_roundup.add(state, article(2), now)
    tomorrow = now  # The second item arriving in the same slot can publish.
    compiled = industry_roundup.compile_due(state, tomorrow, [])
    assert compiled is not None
    assert compiled["articleFormat"] == "roundup"
    assert len(compiled["zh"]["body"]) == 3
    assert len(compiled["en"]["body"]) == 3
    assert len(compiled["sources"]) == 2
    assert [f["factId"] for f in compiled["facts"]] == ["F1", "F2"]
    assert build.prep_article(compiled) is not None
    assert not state["items"]
    assert industry_roundup.compile_due(state, tomorrow, []) is None


def test_routing_uses_news_value_instead_of_word_count():
    assert publication_route(group("Airline adds new lounge seating")).reason == "routine_lounge_seating"
    assert publication_route(group("Airline cuts seasonal routes")).route == "industry_roundup"
    assert publication_route(group("Airline announces a new long-haul route")).route == "standalone"
    southwest = group("Southwest Airlines Named Least Punctual Carrier Among 10 Airlines in North America")
    assert publication_route(southwest).reason == "comparative_punctuality"
    for title in ("マレーシアの国際空港で22歳の日本人女性が転落死",
                  "Woman dies after falling at Kuala Lumpur airport",
                  "吉隆坡國際機場一名女性墜落身亡"):
        assert publication_route(group(title)).reason == "airport_fatality"
    for title in ("EVA Air adds lounge seating", "Airliner emergency landing",
                  "FAA issues airworthiness directive",
                  "Bomb threats hit 25 European flights, trigger fighter escorts"):
        assert publication_route(group(title)).route == "standalone", title


def test_six_hour_editions_and_one_visible_carousel_slot():
    now = datetime(2026, 11, 6, 2, tzinfo=timezone.utc)
    state = {"lastEdition": "", "items": []}
    for n in range(1, 5):
        industry_roundup.add(state, article(n), now)
    first = industry_roundup.compile_due(state, now, [])
    assert first and len(first["roundupItems"]) == 3
    industry_roundup.add(state, article(5), now)
    assert industry_roundup.compile_due(state, now + timedelta(hours=1), [first]) is None
    second = industry_roundup.compile_due(state, now + timedelta(hours=6), [first])
    assert second and second["id"] != first["id"]
    prepared = [build.prep_article(a) for a in (first, second)]
    recent = [dict(prepared[0], id=f"a-global-{n}", roundup_kind=None,
                   published_dt=now + timedelta(hours=6)) for n in range(10)]
    chosen = build.headline_carousel_articles(recent + prepared, now + timedelta(hours=6), pinned_ids=[])
    assert prepared[1] in chosen and prepared[0] not in chosen
    assert len(chosen) == 8
    expired = build.headline_carousel_articles(prepared, now + timedelta(hours=55), pinned_ids=[])
    assert not expired
    assert not build.headline_carousel_articles(prepared, now - timedelta(hours=1), pinned_ids=[])


def test_event_dedup_and_three_item_cap():
    now = datetime(2026, 11, 6, 2, tzinfo=timezone.utc)
    state = {"lastEdition": "", "items": []}
    for n in range(1, 9):
        industry_roundup.add(state, article(n), now, event_key=f"event-{n}")
    compiled = industry_roundup.compile_due(state, now, [
        {"roundupItems": [{"eventKey": "event-1"}], "sources": []}])
    assert len(compiled["roundupItems"]) == 3
    assert all(row["eventKey"] != "event-1" for row in compiled["roundupItems"])
    assert len(state["items"]) == 4
    assert state["history"][0]["reason"] == "already_published"
    for lang, prefix, separator in (("zh", "航空短訊彙整：", "、"),
                                    ("en", "Aviation briefs: ", "; ")):
        assert compiled[lang]["title"] == prefix + separator.join(
            article(n)[lang]["title"] for n in range(2, 5))
    # Overflow remains queued and is consumed in later editions, never dropped.
    second = industry_roundup.compile_due(state, now + timedelta(hours=6), [compiled])
    assert [r["articleId"] for r in second["roundupItems"]] == [
        article(n)["id"] for n in (5, 6, 7)]
    assert [r["article"]["id"] for r in state["items"]] == [article(8)["id"]]


def test_roundup_writer_uses_concise_complete_headlines():
    import write
    prompt = write.group_prompt(group("SITA to acquire CAE airline operations software business"))
    assert "at most 3 independent updates" in prompt
    assert "12–24" in prompt and "5–9" in prompt
    assert "Keep attribution" in prompt
    assert "Never truncate a sentence" in prompt
    assert "compact, self-contained item headlines" not in write.group_prompt(
        group("Airliner crash at airport"))


def test_roundup_does_not_displace_pin_or_taiwan_focus():
    now = datetime(2026, 11, 6, 2, tzinfo=timezone.utc)
    state = {"lastEdition": "", "items": []}
    for n in (1, 2):
        industry_roundup.add(state, article(n), now)
    roundup = build.prep_article(industry_roundup.compile_due(state, now, []))
    pin = dict(roundup, id="a-editor-pin", roundup_kind=None)
    taiwan = dict(roundup, id="a-taiwan", roundup_kind=None,
                  zh={"title": "長榮航空新增臺北航線", "summary": "桃園機場出發"})
    chosen = build.headline_carousel_articles([roundup, taiwan, pin], now,
                                             pinned_ids=[pin["id"]], limit=3)
    assert [a["id"] for a in chosen] == [pin["id"], taiwan["id"], roundup["id"]]
    chosen = build.headline_carousel_articles([roundup, taiwan, pin], now,
                                             pinned_ids=[roundup["id"]], limit=3)
    assert sum(a.get("roundup_kind") == "industry" for a in chosen) == 1


def test_component_followup_cannot_overwrite_multi_event_edition():
    import write
    current = article(1)
    current.update(roundupKind="industry", publishedUtc="2026-10-27T15:00Z")
    record = {"article": current, "urls": industry_roundup._urls(current),
              "titles": [write._norm_title("Event 1")]}
    g = group("Event 1")
    g["items"][0]["publishedUtc"] = current["sourcePublishedUtc"]
    assert write._match_existing_article(g, [record]) is record
    g["updateCandidate"] = True
    assert write._match_existing_article(g, [record]) is None
    g.pop("updateCandidate")
    g["items"][0]["publishedUtc"] = "2026-10-28T00:00Z"
    assert write._match_existing_article(g, [record]) is None


def test_published_muse_copy_is_excerpted_once_with_original_links():
    import copy
    now = datetime(2026, 11, 6, 2, tzinfo=timezone.utc)
    rows = []
    for n in (1, 2):
        a = article(n)
        a.update(publishedUtc=now.isoformat(), cat="biz", writer="scheduled:Meta Muse", facts=[])
        a["zh"]["title"] = f"歐洲航空公司縮減季節航線{n}"
        a["en"]["title"] = f"Airline cuts seasonal routes in Europe {n}"
        a["zh"]["summary"] = f"航空公司調整航班{n}，減少次要機場的班次。"
        rows.append(a)
    original = copy.deepcopy(rows)
    state = {"lastEdition": "", "items": []}
    assert industry_roundup.collect_published(state, rows, now) == 2
    assert not industry_roundup.has_group(state, group("updated published source"))
    compiled = industry_roundup.compile_due(state, now, rows)
    assert compiled and compiled["generationMode"] == "published-news-compilation"
    assert rows == original
    assert rows[0]["zh"]["summary"] in compiled["zh"]["body"][1]
    import airport_codes
    assert not airport_codes.validate_article(compiled)
    assert len([s for s in compiled["sources"] if s["name"].startswith("SKYTICAL")]) == 2
    chosen = build.headline_carousel_articles(
        [build.prep_article(a) for a in rows + [compiled]], now, pinned_ids=[])
    assert [a["id"] for a in chosen] == [compiled["id"]]
    assert industry_roundup.collect_published(state, rows + [compiled], now + timedelta(hours=6)) == 0
    # A safety story and Taiwan story never enter merely because they are short.
    excluded = copy.deepcopy(rows)
    excluded[0]["cat"] = "safety"
    excluded[1]["zh"]["title"] = "長榮航空新增臺北航班"
    assert industry_roundup.collect_published(state, excluded, now) == 0
    standalone = copy.deepcopy(rows[0])
    standalone["en"]["title"] = "Southwest Airlines ranks last for on-time arrivals"
    standalone["zh"]["title"] = "西南航空準點率於北美主要航空公司墊底"
    assert industry_roundup.collect_published(state, [standalone], now) == 0
    # Waiving new-draft facts cannot introduce text absent from a published original.
    assert industry_roundup.collect_published(state, rows, now) == 2
    state["items"][0]["article"]["zh"]["summary"] = "unpublished changed copy"
    assert industry_roundup.compile_due(state, now + timedelta(hours=6), rows) is None
    assert any(r["reason"] == "invalid_published_excerpt" for r in state["history"])


def test_published_source_wins_and_expired_item_is_dropped() -> None:
    now = datetime(2026, 10, 27, 15, 45, tzinfo=timezone.utc)
    state = {"lastEdition": "", "items": []}
    for number in (1, 2, 3):
        assert industry_roundup.add(state, article(number), now)
    compiled = industry_roundup.compile_due(
        state, now, [{"sources": article(1)["sources"]}])
    assert compiled is not None and len(compiled["sources"]) == 2
    assert not state["items"]
    late = now + timedelta(hours=49)
    state = {"lastEdition": "", "items": []}
    assert industry_roundup.add(state, article(4), now)
    assert industry_roundup.compile_due(state, late, []) is None
    assert not state["items"]
    assert {row["reason"] for row in state["history"]} == {"expired"}


def test_roundup_sections_credit_and_sources_render_in_both_languages():
    from bs4 import BeautifulSoup
    from jinja2 import Environment, FileSystemLoader
    now = datetime(2026, 11, 6, 2, tzinfo=timezone.utc)
    state = {"lastEdition": "", "items": []}
    one, two = article(1), article(2)
    one.update(writer="scheduled:Meta Muse", writerModels=["Meta Muse"])
    two["writer"] = "gemini:gemini-3.5-flash"
    for row in (one, two):
        industry_roundup.add(state, row, now)
    compiled = industry_roundup.compile_due(state, now, [])
    assert compiled
    for lang in ("zh", "en"):
        assert all("（來源：" not in p and "(Source:" not in p for p in compiled[lang]["body"])
    # Previously published combined paragraphs retain the new display format too.
    compiled["zh"]["body"][1] += "（來源：Example）"
    prepared = build.prep_article(compiled)
    assert prepared["writer_model"] == "Meta Muse、Gemini 3.5 Flash"
    for lang in ("zh", "en"):
        view = build.art_view(prepared, lang)
        ctx = build.base_ctx(lang, "news", f"news/{compiled['id']}/", title=view['title'],
                             description=view['summary'], ticker=[], build={"date": "2026-11-06 FRI",
                             "utc_hm": "02:00", "tpe_hm": "10:00", "stamp": "2026-11-06 02:00"})
        ctx["a"] = view
        html = Environment(loader=FileSystemLoader(str(Path(__file__).resolve().parents[1] / "templates")),
                           autoescape=True).get_template("article.html").render(**ctx)
        soup = BeautifulSoup(html, "html.parser")
        lead = soup.select_one("[data-lead]")
        assert lead and lead.find_next(id="hero-carousel")
        assert soup.select_one(".article-body").get_text().count(lead.get_text()) == 1
        assert len(soup.select(".roundup-item h2")) == 2
        assert soup.select_one("#hero-story-image[data-image-fallback]") is not None
        assert len(soup.select("[data-hero-index]")) == 2
        assert len(soup.select(".roundup-item p")) == 2
        assert "（來源：" not in soup.select_one(".article-body").get_text()
        footer = soup.select_one(".article-sources").get_text()
        assert "Meta Muse" in footer and "Gemini 3.5 Flash" in footer
        assert "原稿模型：" in footer if lang == "zh" else "Original-report models:" in footer
        assert len(soup.select(".article-source-row a")) == 2
    standalone = dict(compiled, roundupKind=None, articleFormat="full", roundupWriters=[])
    assert build.art_view(build.prep_article(standalone), "zh")["body_sections"] == []


if __name__ == "__main__":
    test_owner_examples_and_urgent_overrides()
    test_queue_deduplication_and_daily_compilation()
    test_published_source_wins_and_expired_item_is_dropped()
    test_routing_uses_news_value_instead_of_word_count()
    test_six_hour_editions_and_one_visible_carousel_slot()
    test_event_dedup_and_three_item_cap()
    test_roundup_writer_uses_concise_complete_headlines()
    test_roundup_does_not_displace_pin_or_taiwan_focus()
    test_component_followup_cannot_overwrite_multi_event_edition()
    test_published_muse_copy_is_excerpted_once_with_original_links()
    test_roundup_sections_credit_and_sources_render_in_both_languages()
    print("PASS industry routing, deduplication and daily compilation")
