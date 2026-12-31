"""Offline source-bound audit, universal review and adaptive routing."""
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import luna_editorial as editorial
from editorial_policy import eligible_providers, news_policy


def story(title="Airline announces a new route to Paris", n=1):
    return {"id": str(n), "items": [{"title": title, "summary": "The airline will operate three flights per week.", "url": f"https://example.com/{n}"}]}


def provider(name, model="test"):
    return SimpleNamespace(name=name, model=model)


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    monkeypatch.setenv("AVWIRE_LUNA_EDITORIAL", "true")


def test_ordinary_story_switches_after_two_distinct_failed_platforms():
    rows = [provider("gemini", "gemini-3.6-flash"), provider("gemini", "gemini-3.5-flash"),
            provider("nvidia"), provider("groq"), provider("openai", "gpt-6-luna")]
    assert [p.name for p in editorial.routes(story(), rows, rows)] == ["gemini", "nvidia", "openai", "gemini", "groq"]


@pytest.mark.parametrize("title", ["EVA Air announces Taipei flights", "Airliner crash at airport", "FAA issues emergency airworthiness directive"])
def test_important_story_switches_after_primary_failure_and_always_reviews(title):
    rows = [provider("gemini"), provider("nvidia"), provider("openai")]
    assert [p.name for p in editorial.routes(story(title), rows, rows)][:2] == ["gemini", "openai"]
    assert editorial.selected(story(title))


def test_elapsed_time_promotes_luna_before_second_platform():
    rows = [provider("gemini"), provider("nvidia"), provider("openai")]
    with patch.object(editorial.time, "monotonic", side_effect=[0, 0, 61, 62]):
        assert [p.name for p in editorial.routes(story(), rows, rows)][:2] == ["gemini", "openai"]


def test_dead_routes_do_not_receive_calls():
    rows = [provider("gemini"), provider("nvidia"), provider("openai")]
    assert [p.name for p in editorial.routes(story(), rows, rows[1:])] == ["nvidia", "openai"]


def test_scheduled_routes_try_all_eligible_free_models_before_luna(monkeypatch):
    monkeypatch.setenv("AVWIRE_FREE_FIRST", "true")
    first = provider("gemini", "gemini-3.6-flash")
    second = provider("nvidia")
    third = provider("cloudflare")
    sibling = provider("gemini", "gemini-3.5-flash")
    luna = provider("openai", "gpt-6-luna")
    rows = [luna, first, second, third, sibling]
    expected = [first, second, third, sibling, luna]
    assert list(editorial.routes(story(), rows, rows)) == expected
    urgent = story("Airliner crash at airport")
    assert list(editorial.routes(urgent, rows, rows)) == expected
    assert list(editorial.routes(urgent, rows, rows[1:])) == rows[1:]


def test_free_editorial_audit_uses_independent_models_before_openai(monkeypatch):
    import write
    from unittest.mock import Mock

    writer = provider("gemini", "gemini-3.6-flash")
    writer.label = "gemini:gemini-3.6-flash"
    sibling = provider("gemini", "gemini-3.5-flash")
    sibling.label = "gemini:gemini-3.5-flash"
    free = provider("nvidia")
    free.label = "nvidia:test"
    paid = provider("openai", "gpt-6-luna")
    paid.label = "openai:gpt-6-luna"
    result = {"status": "pass", "issues": []}
    audit = Mock(side_effect=[{"status": "unavailable", "issues": []}, result])
    monkeypatch.setattr(editorial, "audit", audit)
    assert write._editorial_audit(
        story(), {}, writer, [paid, writer, sibling, free], float("inf"), True
    ) == (result, sibling)
    assert [call.args[0] for call in audit.call_args_list] == [free, sibling]


def test_ordinary_only_grants_luna_not_other_paid_providers():
    rows = [provider("openai"), provider("anthropic"), provider("wechat"), provider("nvidia")]
    assert eligible_providers(story(), rows) == [rows[0], rows[3]]
    niche = story("Airbus completes aircraft flight tests")
    assert news_policy(niche).priority == "niche"
    assert eligible_providers(niche, rows) == [rows[3]]
    assert editorial.selected(niche)


def test_every_scheduled_story_requires_review(monkeypatch):
    assert all(editorial.selected(story(n=n)) for n in range(1000))
    monkeypatch.setenv("AVWIRE_LUNA_EDITORIAL", "false")
    assert not editorial.selected(story())


def audit_fixture():
    draft = {"zh": {"title": "每週五班", "summary": "", "body": []},
             "en": {"title": "Five weekly flights", "summary": "", "body": []}}
    sources = [{"text": "The airline will operate three flights per week."}]
    issue = {"path": "en.title", "draftQuote": "Five weekly flights", "sourceIndex": 0,
             "sourceQuote": "operate three flights per week", "explanation": "Frequency differs from the source."}
    return draft, sources, {"status": "issues", "issues": [issue]}


def test_audit_requires_both_source_and_affected_field_quotes():
    draft, sources, result = audit_fixture()
    assert editorial.validate(result, draft, sources) == result
    for key, value in (("sourceIndex", 2), ("sourceQuote", "fabricated evidence"),
                       ("draftQuote", "Not in the draft"), ("path", "facts.0")):
        bad = copy.deepcopy(result)
        bad["issues"][0][key] = value
        with pytest.raises(ValueError):
            editorial.validate(bad, draft, sources)
    with pytest.raises(ValueError):
        editorial.validate({"status": "pass", "issues": result["issues"]}, draft, sources)


def test_audit_does_not_persist_sources_or_private_model_names(tmp_path, monkeypatch):
    monkeypatch.setattr(editorial, "DATA_DIR", tmp_path)
    p = Mock()
    p.budget_purpose = "draft"
    p.available.return_value = True
    p._responses_call.return_value = json.dumps({"status": "pass", "issues": []})
    draft, _, _ = audit_fixture()
    assert editorial.audit(p, draft, story())["status"] == "pass"
    assert p.budget_purpose == "draft"
    text = (tmp_path / "luna-editorial.json").read_text(encoding="utf-8")
    assert "flights per week" not in text and "sourceQuote" not in text


def test_refusal_invalid_result_or_budget_failure_holds_review(tmp_path, monkeypatch):
    monkeypatch.setattr(editorial, "DATA_DIR", tmp_path)
    p = Mock()
    p.budget_purpose = "draft"
    p._responses_call.side_effect = RuntimeError("budget exhausted")
    draft, _, _ = audit_fixture()
    assert editorial.audit(p, draft, story())["status"] == "unavailable"
    assert editorial.audit(None, draft, story())["status"] == "unavailable"


@pytest.mark.parametrize("tier", [None, "fast", "standard", "deep"])
@pytest.mark.parametrize("repair", [False, True])
def test_luna_always_uses_max_for_manual_drafting_and_repairs(tier, repair):
    from providers import OpenAIProvider
    from model_config import manual_reasoning_profile
    p = OpenAIProvider(reasoning_tier=tier)
    assert p._effort(repair) == "max"
    assert p.reasoning_effective == "reasoning.effort=max"
    if tier:
        assert manual_reasoning_profile("openai", "gpt-6-luna", tier)["wire"]["reasoning"]["effort"] == "max"
    p.budget_purpose = "review"
    assert p._responses_output_tokens(repair) is None


def test_briefing_and_its_repairs_keep_max_despite_stale_environment(monkeypatch):
    import briefing_writer
    monkeypatch.setenv("BRIEFING_WRITER_EFFORT", "low")
    p = briefing_writer.make_provider()
    assert p._effort(False) == p._effort(True) == "max"
    assert p._responses_output_tokens(False) is p._responses_output_tokens(True) is None


@pytest.mark.parametrize("repair", [False, True])
@pytest.mark.parametrize("caller", ["draft", "briefing", "iata", "opencode"])
def test_actual_response_payload_omits_only_luna_output_limit(caller, repair):
    from providers import OpenAIProvider, OpenCodeProvider
    from briefing_writer import make_provider
    from iata_audit import AuditProvider, State
    factories = {"draft": OpenAIProvider, "briefing": make_provider,
                 "iata": lambda: AuditProvider(State()), "opencode": OpenCodeProvider}
    provider = factories[caller]()
    response = Mock(status_code=200)
    response.json.return_value = {"status": "completed", "output_text": '{"ok":true}',
                                  "usage": {"input_tokens": 20, "output_tokens": 96000}}
    provider._responses_api_key = Mock(return_value="fake-key")
    provider._post_json = Mock(return_value=response)
    provider._responses_call("system", "source", {"type": "object"}, repair)
    payload = provider._post_json.call_args.args[1]
    if caller == "opencode":
        assert payload["max_output_tokens"] == (8192 if repair else 16384)
    else:
        assert "max_output_tokens" not in payload
        assert payload["reasoning"]["effort"] == "max"


def test_luna_ignores_expired_attempt_story_and_run_deadlines(monkeypatch):
    import write
    from providers import OpenAIProvider
    from draft_recovery import draft_timeout, ProviderCallTimeout
    p = OpenAIProvider()
    p.draft = Mock(return_value={"status": "reject", "decisionReason": "No usable current source."})
    assert write._provider_attempt_allowance(p, deadline=0, max_attempt_seconds=1) == float("inf")
    assert write._provider_chain_budget([p]) == float("inf")
    assert write._fallback_reserve_seconds([p]) == 0
    with draft_timeout(float("inf")):
        candidate, facts = write._validated_draft(p, story(), tries=1, deadline=0, max_attempt_seconds=1)
    assert candidate["status"] == "reject" and not facts and p.draft.call_count == 1
    with pytest.raises(ProviderCallTimeout):
        with draft_timeout(0):
            pass

def test_flash_requires_exact_field_and_source():
    draft, sources, result = audit_fixture()
    draft["flash"] = {"en": "Five weekly flights", "zh": "每週三班"}
    result["issues"][0]["path"] = "flash.en"
    assert editorial.validate(result, draft, sources) == result
    result["issues"][0]["path"] = "flash.zh"
    with pytest.raises(ValueError):
        editorial.validate(result, draft, sources)


def test_unavailable_ordinary_audit_never_releases_unchecked_or_failed_repair(monkeypatch):
    import write
    writer = SimpleNamespace(name="gemini", model="gemini-3.6-flash", label="gemini:writer")
    paid = SimpleNamespace(name="openai", label="openai:luna")
    missing = {"status": "unavailable", "issues": []}
    draft, _, flagged = audit_fixture()
    audit = Mock(return_value=missing)
    monkeypatch.setattr(editorial, "audit", audit)
    args = (story(), draft, writer, [], [writer, paid], True, {}, None)
    assert write._review_before_publish(*args)[0] == "unavailable"
    assert audit.call_args.args[0] is writer
    audit.side_effect = [flagged, missing]
    repaired = copy.deepcopy(draft)
    repaired["zh"]["title"] = "每週三班"
    repaired["en"]["title"] = "Three weekly flights"
    repair = Mock(return_value=({**repaired, "status": "publish_brief"}, []))
    monkeypatch.setattr(write, "_validated_draft", repair)
    assert write._review_before_publish(*args)[0] == "unavailable"
    assert repair.call_count == 1
    assert json.loads(repair.call_args.kwargs["editorial_feedback"])["verifiedIssues"] == flagged["issues"]
    assert all(call.args[0] is writer for call in audit.call_args_list)


def test_known_padding_is_rejected_without_matching_real_event_time():
    import write
    for text in ("完整標題為「Why Horizon Air」", "這個時間戳記代表報導刊登時間。",
                 "這篇故事邀請讀者瞭解交付流程。"):
        assert write.editorial_process_error({"zh": {"body": [text]}})
    assert not write.editorial_process_error({"zh": {"body": ["首班航班於12月19日出發。"]}})


def test_sole_qualified_reviewer_gets_remaining_window(monkeypatch):
    import write
    writer = SimpleNamespace(name="openai", label="openai:luna")
    reviewer = SimpleNamespace(name="gemini", model="gemini-3.6-flash", label="gemini:other")
    monkeypatch.setattr(write.time, "monotonic", lambda: 100)
    result = {"status": "pass", "issues": []}
    monkeypatch.setattr(editorial, "audit", Mock(return_value=result))
    with patch.object(write, "draft_timeout") as limit:
        assert write._editorial_audit(story(), {}, writer, [writer, reviewer], 158, True) == (result, reviewer)
        limit.assert_called_once_with(58)
