"""Offline admission, quarantine, diagnostics and latency regression checks."""
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pipeline'))
import free_provider_probe as probe
import providers
import write


def response(code, body):
    return SimpleNamespace(status_code=code, json=lambda: body, headers={})


def paired_fixture(provider, source, *, record_run=None, **kwargs):
    assert source["id"] == "free-provider-probe-h140-v1"
    folder = Path(provider.barrier_dir)
    (folder / provider.name).touch()
    peer = folder / ("groq" if provider.name == "gemini" else "gemini")
    until = time.monotonic() + 12
    while not peer.exists():
        assert time.monotonic() < until, "independent probes did not overlap"
        time.sleep(0.02)
    provider.http_calls += 1
    if record_run:
        record_run({"label": provider.label})
    return {"status": "publish_brief"}, [{"factId": "F1"}]


class AdvancingClock:
    """A monotonic test clock that advances slightly on every read."""

    def __init__(self):
        self.value = 0.0

    def monotonic(self):
        self.value += 0.0001
        return self.value

    def advance(self, seconds):
        self.value += seconds


def test_independent_accounts_overlap_without_losing_checks_or_accounting(tmp_path):
    import usage
    models = [providers.GeminiProvider("gemini-3.6-flash"), providers.GroqProvider("openai/gpt-oss-120b")]
    for model in models:
        model.barrier_dir = str(tmp_path)
    with patch.object(probe, "catalog", side_effect=lambda model: {model.model}), \
            patch.object(probe, "HEALTH_PATH", tmp_path / "routes.json"), \
            patch.object(usage, "record_run") as record_run:
        result = probe.prepare_routes(models, datetime.now(timezone.utc), paired_fixture,
                                      time_budget=480, parallel=True)
        assert result == models
        assert [p.http_calls for p in models] == [1, 1]
        assert all(row["status"] == "verified" for row in probe.load_routes().values())
        record_run.assert_called_once_with({"label": models[1].label})


def test_draft_503_retires_only_the_failed_cached_route(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setenv("AVWIRE_FREE_FIRST", "true")
    monkeypatch.setattr(probe, "HEALTH_PATH", tmp_path / "routes.json")
    failed = providers.GeminiProvider("gemma-4-31b-it")
    peer = providers.GeminiProvider("gemma-4-26b-a4b-it")
    alive = [failed, peer]
    for p in alive:
        probe.record(p.label, passed=True, now=now)
    assert write._record_transient_platform_failure(
        failed, providers.ProviderError("HTTP 503 code=UNAVAILABLE"), alive, set(), {})
    assert alive == [peer]
    assert probe.load_routes()[failed.label]["status"] == "waiting"
    assert probe.prepare_routes([failed, peer], now, paired_fixture) == [peer]
    assert providers.classify_failure(providers.ProviderBudgetError("local limit")) == "budget_denied"


def test_optional_checks_wait_only_with_two_recent_independent_hosts(tmp_path, monkeypatch):
    now = datetime(2026, 12, 28, tzinfo=timezone.utc)
    a = providers.GeminiProvider("gemini-3.6-flash")
    b = providers.GroqProvider("openai/gpt-oss-120b")
    other = providers.GeminiProvider("gemma-4-31b-it")
    for index, (age, recovery, force, wait) in enumerate([
            (0, False, False, True), (6, False, False, False),
            (0, True, False, False), (0, False, True, False)]):
        monkeypatch.setattr(probe, "HEALTH_PATH", tmp_path / f"{index}.json")
        probe.record(a.label, passed=True, now=now, schema_mode="prompt")
        probe.record(b.label, passed=True, now=now)
        before = probe.load_routes()
        calls = []

        def validate(provider, *args, **kwargs):
            calls.append(provider.label)
            return {"status": "publish_brief"}, [{"factId": "F1"}]

        with patch.object(probe, "catalog", return_value={a.model, b.model, other.model}) as catalog:
            result = probe.prepare_routes([a, other, b], now + timedelta(hours=age),
                                          validate, time_budget=480, recovering=recovery, force=force)
        if wait:
            assert result == [a, b] and a.json_schema_mode == "prompt"
            assert not calls and not catalog.called and probe.load_routes() == before
        else:
            assert other.label in calls and other in result


def test_stall_probes_independent_route_before_cached_host_siblings(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(probe, "HEALTH_PATH", tmp_path / "routes.json")
    cached = providers.GeminiProvider("gemma-4-31b-it")
    peer = providers.GeminiProvider("gemini-3.6-flash")
    other = providers.GroqProvider("openai/gpt-oss-120b")
    probe.record(cached.label, passed=True, now=now)
    monkeypatch.setattr(probe, "catalog", lambda p: {p.model})
    calls = []

    def validate(p, fixture, **kwargs):
        calls.append(p.label)
        return {"status": "publish_brief"}, [{"factId": "F1"}]

    result = probe.prepare_routes([cached, peer, other], now, validate,
                                  time_budget=480, recovering=True)
    assert calls == [other.label]
    assert result == [cached, other]
    assert peer.label not in probe.load_routes()


def test_stall_with_cached_route_does_not_wait_eight_minutes(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(probe, "HEALTH_PATH", tmp_path / "routes.json")
    cached = providers.GeminiProvider("gemma-4-31b-it")
    probe.record(cached.label, passed=True, now=now)
    pending = [providers.GeminiProvider(m) for m in ("gemini-3.6-flash", "gemini-3.5-flash")]
    monkeypatch.setattr(probe, "catalog", lambda p: {q.model for q in pending})
    clock = [0]
    monkeypatch.setattr(probe.time, "monotonic", lambda: clock[0])

    def slow(p, fixture, **kwargs):
        clock[0] = kwargs["deadline"]
        raise TimeoutError("simulated slow provider")

    assert probe.prepare_routes([cached, *pending], now, slow, time_budget=480,
                                recovering=True) == [cached]
    assert 0 < clock[0] <= probe.ROUTINE_PROBE_BUDGET_SECONDS


def test_recovery_repair_stays_in_one_slot_and_requires_evidence(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    route = providers.GroqProvider("openai/gpt-oss-120b")
    clock = AdvancingClock()
    monkeypatch.setattr(probe.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(probe, "catalog", lambda p: {p.model})
    for recovering, evidence in ((False, True), (True, False), (True, True)):
        path = tmp_path / f"{recovering}-{evidence}.json"
        monkeypatch.setattr(probe, "HEALTH_PATH", path)
        calls = []

        def validate(p, source, *, tries, deadline, **kwargs):
            calls.append((tries, deadline - clock.value))
            if tries == 1:
                raise write.DraftInvalid("brief contract: 66 English words")
            return {"status": "publish_brief"}, [{"factId": "F1"}] if evidence else []

        result = probe.prepare_routes([route], now, validate, time_budget=480, recovering=recovering)
        assert len(calls) == 1 and calls[0][0] == (2 if recovering else 1)
        assert 179 < calls[0][1] <= 180
        assert result == ([route] if recovering and evidence else [])
        assert probe.load_routes()[route.label]["status"] == ("verified" if result else "waiting")


def test_live_admission_cuts_optional_probe_time_and_rotates_candidates(tmp_path):
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    cached = providers.GeminiProvider("gemini-3.6-flash")
    first = providers.GeminiProvider("gemini-3.5-flash")
    second = providers.GeminiProvider("gemini-3.1-flash-lite")

    def run_pair(clock, path, time_budget, *, old_budget=False):
        checked = []

        def catalog(route):
            clock.advance(21)  # one bounded account-catalog lookup
            return {first.model, second.model}

        def validate(route, fixture, **kwargs):
            assert fixture["id"] == "free-provider-probe-h140-v1"
            assert kwargs["max_attempt_seconds"] == probe.PROBE_SECONDS
            assert kwargs["deadline"] - clock.value >= probe.PROBE_SECONDS - 0.01
            checked.append(route.label)
            clock.advance(probe.PROBE_SECONDS)
            return {"status": "publish_brief"}, [{"factId": "F1"}]

        with patch.object(probe, "HEALTH_PATH", path), \
                patch.object(probe, "model_route_allowed", return_value=True), \
                patch.object(probe, "catalog", side_effect=catalog), \
                patch.object(probe.time, "monotonic", side_effect=clock.monotonic):
            probe.record(cached.label, passed=True, now=now)
            if old_budget:
                # Reproduce the former hourly allowance for the before timing.
                with patch.object(probe, "ROUTINE_PROBE_BUDGET_SECONDS", 480):
                    result = probe.prepare_routes(
                        [cached, first, second], now, validate,
                        time_budget=time_budget, parallel=False)
            else:
                result = probe.prepare_routes(
                    [cached, first, second], now, validate,
                    time_budget=time_budget, parallel=False)
            return result, checked, probe.load_routes()

    before_clock = AdvancingClock()
    before_start = before_clock.value
    before, before_checked, _ = run_pair(
        before_clock, tmp_path / "before-routes.json", 480, old_budget=True)
    before_elapsed = before_clock.value - before_start
    assert before == [cached, first, second]
    assert before_checked == [first.label, second.label]
    assert abs(before_elapsed - 381) < 0.01

    after_clock = AdvancingClock()
    after_start = after_clock.value
    after, after_checked, after_rows = run_pair(
        after_clock, tmp_path / "after-routes.json", 480)
    after_elapsed = after_clock.value - after_start
    assert after == [cached, first]
    assert after_checked == [first.label]
    assert second.label not in after_rows
    assert abs(after_elapsed - 201) < 0.01

    def catalog(route):
        after_clock.advance(21)
        return {route.model}

    def validate(route, fixture, **kwargs):
        assert kwargs["deadline"] - after_clock.value >= probe.PROBE_SECONDS - 0.01
        after_clock.advance(probe.PROBE_SECONDS)
        after_checked.append(route.label)
        return {"status": "publish_brief"}, [{"factId": "F1"}]

    with patch.object(probe, "HEALTH_PATH", tmp_path / "after-routes.json"), \
            patch.object(probe, "model_route_allowed", return_value=True), \
            patch.object(probe, "catalog", side_effect=catalog), \
            patch.object(probe.time, "monotonic", side_effect=after_clock.monotonic):
        next_hour = probe.prepare_routes(
            [cached, first, second], now + timedelta(hours=1), validate,
            time_budget=480, parallel=False)
        assert next_hour == [cached, first, second]
        assert after_checked == [first.label, second.label]
        assert probe.load_routes()[second.label]["status"] == "verified"


def test_routine_catalog_timeout_is_deferred_without_route_failure(tmp_path):
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    cached = providers.GeminiProvider("gemini-3.6-flash")
    candidate = providers.GeminiProvider("gemini-3.5-flash")
    clock = AdvancingClock()
    validation_calls = []
    path = tmp_path / "routes.json"

    def slow_catalog(_route):
        clock.advance(probe.ROUTINE_PROBE_MARGIN_SECONDS + 1)
        raise TimeoutError("simulated catalog budget timeout")

    with patch.object(probe, "HEALTH_PATH", path), \
            patch.object(probe, "model_route_allowed", return_value=True), \
            patch.object(probe, "catalog", side_effect=slow_catalog), \
            patch.object(probe.time, "monotonic", side_effect=clock.monotonic):
        probe.record(cached.label, passed=True, now=now)
        first_run = probe.prepare_routes(
            [cached, candidate], now, lambda *args, **kwargs: validation_calls.append(args),
            time_budget=480, parallel=False)
        assert first_run == [cached]
        assert candidate.label not in probe.load_routes()
        assert validation_calls == []

    def catalog(route):
        clock.advance(21)
        return {route.model}

    def validate(route, fixture, **kwargs):
        assert kwargs["deadline"] - clock.value >= probe.PROBE_SECONDS - 0.01
        clock.advance(probe.PROBE_SECONDS)
        return {"status": "publish_brief"}, [{"factId": "F1"}]

    with patch.object(probe, "HEALTH_PATH", path), \
            patch.object(probe, "model_route_allowed", return_value=True), \
            patch.object(probe, "catalog", side_effect=catalog), \
            patch.object(probe.time, "monotonic", side_effect=clock.monotonic):
        next_hour = probe.prepare_routes(
            [cached, candidate], now + timedelta(hours=1), validate,
            time_budget=480, parallel=False)
        assert next_hour == [cached, candidate]
        assert probe.load_routes()[candidate.label]["status"] == "verified"


def main():
    now = datetime(2026, 10, 24, tzinfo=timezone.utc)
    p = SimpleNamespace(name='gemini', model='gemini-3.6-flash', label='gemini:test', requires_verification=True)
    paid = SimpleNamespace(name='openai', model='gpt-6-luna', label='openai:paid', requires_verification=False)
    calls = []
    def validate(provider, source, **kwargs):
        calls.append((provider.label, source['id'], kwargs))
        return {'status': 'publish_brief'}, [{'factId': 'F1'}]
    with tempfile.TemporaryDirectory() as tmp, patch.object(probe, 'HEALTH_PATH', Path(tmp)/'health.json'):
        with patch.object(probe, 'catalog', return_value={p.model}):
            assert probe.prepare_routes([p, paid], now, validate) == [p, paid]
            assert len(calls) == 1 and calls[0][2]['max_attempt_seconds'] == 180
            assert probe.prepare_routes([p], now+timedelta(hours=1), validate) == [p]
            assert len(calls) == 1, 'verified routes are not probed every hour'
            assert probe.prepare_routes([p], now+timedelta(hours=25), validate) == [p]
            assert len(calls) == 2
        with patch.object(probe, 'catalog', return_value=set()):
            assert probe.prepare_routes([p], now, validate, force=True) == []
            assert probe.load_routes()[p.label]['status'] == 'unavailable'
            assert len(calls) == 2, 'absent model does not receive a generation request'
        with patch.object(probe, 'catalog', side_effect=AssertionError('must remain quarantined')):
            assert not probe.prepare_routes([p], now+timedelta(hours=2), validate)
        def reject(*args, **kwargs):
            return {'status':'reject'}, []
        with patch.object(probe, 'catalog', return_value={p.model}):
            assert not probe.prepare_routes([p], now, reject, force=True)
        assert probe.load_routes()[p.label]['status'] == 'waiting'
        exc = providers.ProviderRouteError(response(400, {'error':{'status':'INVALID_ARGUMENT', 'message':'Unknown name "thinkingConfig". SOURCE secret prompt nvapi-SECRET https://private.example/'}}))
        assert probe.quarantine(p, exc)
        row = probe.load_routes()[p.label]
        assert row['failureClass'] == 'invalid_request'
        diagnostic = json.dumps(row)
        assert 'thinkingConfig' in diagnostic and 'unsupported_field' in diagnostic
        assert all(word not in diagnostic for word in ('SOURCE', 'secret prompt', 'nvapi-SECRET', 'private.example'))
        assert providers.classify_failure(providers.ProviderRouteError(response(404, {}))) == 'model_unavailable'
        assert not probe.quarantine(p, providers.ProviderError('HTTP 503'))
        nim = providers.NvidiaProvider('nvidia/nemotron-3-ultra-550b-a55b')
        attempted = [nim, paid]
        with patch.object(probe, 'catalog', return_value={nim.model, probe.FALLBACK_MODEL}):
            result = probe.prepare_routes(attempted, now, validate, force=True)
        assert [x.model for x in result] == [nim.model, probe.FALLBACK_MODEL, paid.model]
        assert attempted == result, 'added free fallback remains in usage accounting'
        rows = probe.load_routes()
        assert rows[nim.label]['probeVersion'] > probe.PROBE_VERSION
        rows[nim.label]['probeVersion'] = probe.PROBE_VERSION
        probe.save_json(probe.HEALTH_PATH, {'routes': rows})
        assert nim.label not in probe.load_routes()
        with patch.object(probe, 'catalog', return_value={nim.model}):
            assert nim in probe.prepare_routes([nim, paid], now, validate, time_budget=240)
        assert calls[-1][0] == nim.label and calls[-1][2]['tries'] == 2
        blocked = providers.OpenRouterProvider('particle-ai/particle-1:free')
        attempted = [blocked, paid]
        with patch.object(probe.requests, 'get') as get:
            assert probe.prepare_routes(attempted, now, validate, force=True) == [paid]
            assert attempted == [paid]
            get.assert_not_called()
        with patch.object(probe, 'FALLBACK_MODEL', 'unapproved-model'), patch.object(
                probe, 'catalog', return_value={nim.model}) as lookup:
            assert probe.prepare_routes([nim, paid], now, validate, force=True) == [nim, paid]
            lookup.assert_called_once_with(nim)
        assert all(call[1] == 'free-provider-probe-h140-v1' for call in calls)
        cf_routes = [providers.CloudflareProvider(model) for model in (
            '@cf/openai/gpt-oss-120b', '@cf/qwen/qwen3.8-27b')]
        with patch.object(probe, 'catalog', side_effect=lambda route: {route.model}) as lookup:
            assert probe.prepare_routes(cf_routes, now, validate, force=True) == cf_routes
            assert lookup.call_count == 2, 'Cloudflare search is specific to each model'
            new = providers.GeminiProvider('gemini-4-hydrogen')
            assert probe.prepare_routes([new, *cf_routes, paid], now, validate, time_budget=0) == [*cf_routes, paid]
            assert new.label not in probe.load_routes(), 'deferred checks do not quarantine the route'
            assert lookup.call_count == 2
        next_now = now + timedelta(hours=25)
        elapsed = 0

        def validate_slowly(*args, **kwargs):
            nonlocal elapsed
            elapsed = 75
            return validate(*args, **kwargs)

        with patch.object(probe, 'catalog', side_effect=lambda route: {route.model}), \
                patch.object(probe.time, 'monotonic', side_effect=lambda: elapsed):
            result = probe.prepare_routes([*cf_routes, new, paid], next_now, validate_slowly, time_budget=75)
        assert result == [new, paid], 'never-checked models get a turn before expired routes'
    pages = [response(200, {'models':[
        {'name':'models/'+p.model, 'supportedGenerationMethods':['generateContent']},
        {'name':'models/embedding-only', 'supportedGenerationMethods':['embedContent']}],
        'nextPageToken':'second'}), response(200, {'models':[
        {'name':'models/gemini-3.5-flash', 'supportedGenerationMethods':['generateContent']}]})]
    with patch.dict(os.environ, {'GEMINI_API_KEY':'test-only'}), patch.object(probe.requests, 'get', side_effect=pages) as get:
        assert probe.catalog(p) == {p.model, 'gemini-3.5-flash'}
        assert get.call_args_list[1].kwargs['params']['pageToken'] == 'second'
    for cls in (providers.GeminiProvider, providers.NvidiaProvider, providers.OpenRouterProvider):
        assert cls.max_attempt_seconds == 180 and cls.group_budget_seconds >= 360
    assert providers.WechatProvider.max_attempt_seconds == 60
    import write
    free = providers.GeminiProvider('gemini-3.6-flash')
    fallback = providers.OpenAIProvider('gpt-6-luna')
    assert write._preferred_attempt_cap(free) == 180
    assert write._provider_chain_budget([free]) >= 360
    assert write._provider_chain_budget([free, fallback]) >= write._fallback_reserve_seconds([fallback])+180
    print('PASS route verification, fixed-source admission, expiry, 400/404 quarantine, secret-safe errors and 180s budgets')


if __name__ == '__main__':
    main()


def test_repeated_probe_failure_is_optional_only_with_healthy_route(tmp_path, monkeypatch):
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
    cached = providers.GeminiProvider("gemini-3.6-flash")
    slow = providers.GeminiProvider("gemini-3.5-flash")
    monkeypatch.setattr(probe, "HEALTH_PATH", tmp_path / "routes.json")
    monkeypatch.setattr(probe, "catalog", lambda p: {p.model})
    probe.record(cached.label, passed=True, now=now)
    probe.record(slow.label, failure="timeout", now=now - timedelta(hours=1))
    probe.save_json(tmp_path / "usage.json", {"recentRuns": [
        {"workflow": "provider_probe", "startedUtc": probe.iso_minute(now - timedelta(hours=h)),
         "finalModel": slow.label, "result": "probe_failed"} for h in (2, 1)]})
    calls = []

    def validate(p, fixture, **kwargs):
        calls.append(p.label)
        return {"status": "publish_brief"}, [{"factId": "F1"}]

    assert probe.prepare_routes([cached, slow], now, validate, time_budget=480) == [cached]
    assert not calls
    assert probe.prepare_routes([slow], now, validate, time_budget=480) == [slow]
    assert calls == [slow.label]
    assert not probe._repeated_failures(now + timedelta(hours=6))
