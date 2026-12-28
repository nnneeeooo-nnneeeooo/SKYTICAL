"""Free-route admission using one fixed, public, quote-verified news source.

Reports contain only route IDs, finite failure diagnostics and timestamps.
No generated text, prompts or API responses are persisted. A failed probe
never grants admission; retries observe per-route backoff across hourly runs.
"""
from __future__ import annotations

import argparse
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from multiprocessing import get_context
from datetime import timedelta

import requests

from common import DATA_DIR, ROOT, iso_minute, load_json, now_utc, parse_iso, save_json
from draft_recovery import draft_timeout
from editorial_policy import is_free_provider
from model_config import model_route_allowed
from providers import (NVIDIA_DEFAULT_MODEL, NvidiaProvider, ProviderError, classify_failure,
                       safe_api_error, safe_failure_message)

HEALTH_PATH = DATA_DIR / "provider-routes.json"
FIXTURE_PATH = ROOT / "config" / "free_provider_probe.json"
PROBE_SECONDS = 180
# Preserve one complete route-generation slot when a live verified route is
# already available. The extra 30 seconds cover the account-catalog lookup;
# if that lookup takes longer, the candidate is deferred without a failure.
ROUTINE_PROBE_MARGIN_SECONDS = 30
ROUTINE_PROBE_BUDGET_SECONDS = PROBE_SECONDS + ROUTINE_PROBE_MARGIN_SECONDS
# API signatures/prompts change independently of the model ID.
PROBE_VERSION = 3
NEMOTRON_ULTRA_ROUTE = f"nvidia:{NVIDIA_DEFAULT_MODEL}"
FALLBACK_MODEL = "qwen/qwen3.5-397b-a17b"
MODEL_QUOTA_PROVIDERS = frozenset({"gemini", "groq"})
TRANSIENT_FAILURES = frozenset({"timeout", "connection", "http_error", "provider_failure"})


def _probe_version(label):
    return PROBE_VERSION + (label == NEMOTRON_ULTRA_ROUTE)


def load_routes():
    raw = load_json(HEALTH_PATH, {})
    rows = raw.get("routes", {}) if isinstance(raw, dict) else {}
    kept = {}
    for label, row in rows.items() if isinstance(rows, dict) else []:
        if not isinstance(row, dict) or row.get("status") not in {"verified", "waiting", "unavailable"}:
            continue
        try:
            parse_iso(row["untilUtc"])
        except (KeyError, TypeError, ValueError):
            continue
        if row.get("probeVersion") == _probe_version(label):
            kept[label] = {k: row.get(k) for k in (
                "status", "untilUtc", "checkedUtc", "failureClass", "diagnostic", "probeVersion", "schemaMode")}
    return kept


def record(label, *, passed=False, failure="provider_failure", diagnostic="", now=None, schema_mode=None):
    now = now or now_utc()
    rows = load_routes()
    unavailable = failure == "model_unavailable"
    if failure == "rate_limit":
        cooldown = timedelta(minutes=1)
    elif passed or unavailable:
        cooldown = timedelta(hours=24)
    elif failure in TRANSIENT_FAILURES:
        cooldown = timedelta(minutes=50)
    else:
        cooldown = timedelta(hours=6)
    rows[label] = {"status": "verified" if passed else "unavailable" if unavailable else "waiting",
                   "checkedUtc": iso_minute(now),
                   "untilUtc": iso_minute(now + cooldown),
                   "failureClass": None if passed else failure,
                   "diagnostic": None if passed else safe_failure_message(diagnostic),
                   "probeVersion": _probe_version(label),
                   "schemaMode": schema_mode if schema_mode in {"native", "prompt"} else None}
    save_json(HEALTH_PATH, {"schemaVersion": 1, "routes": rows})
    return rows[label]


def quarantine(provider, exc):
    kind = classify_failure(exc)
    if kind not in {"invalid_request", "model_unavailable", "rate_limit"}:
        return False
    record(provider.label, failure=kind, diagnostic=str(exc))
    return True


def catalog(provider):
    """Confirm configured IDs against the account catalog, without logging bodies."""
    import os
    if not model_route_allowed(provider.name, provider.model):
        raise ProviderError(f"Model route is not allowed: {provider.label}")
    if provider.name == "gemini":
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        headers = {"x-goog-api-key": os.environ["GEMINI_API_KEY"]}
    elif provider.name == "nvidia":
        url = "https://integrate.api.nvidia.com/v1/models"
        headers = {"Authorization": "Bearer " + os.environ["NVIDIA_API_KEY"]}
    elif provider.name == "groq":
        url = "https://api.groq.com/openai/v1/models"
        headers = {"Authorization": "Bearer " + os.environ["GROQ_API_KEY"]}
    elif provider.name == "cloudflare":
        # Exact-name filter avoids catalog pagination and confirms this route.
        account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
        url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/models/search"
        headers = {"Authorization": "Bearer " + os.environ["CLOUDFLARE_API_TOKEN"]}
    else:
        url, headers = "https://openrouter.ai/api/v1/models", {}
    ids, token = set(), None
    for _ in range(10):
        params = {"pageSize": 1000} if provider.name == "gemini" else {}
        if provider.name == "cloudflare":
            params = {"search": provider.model, "per_page": 100}
        if token:
            params["pageToken"] = token
        try:
            response = requests.get(url, headers=headers, params=params, timeout=(5, 20))
        except requests.RequestException as exc:
            raise ProviderError(type(exc).__name__) from exc
        if response.status_code >= 400:
            raise ProviderError(safe_api_error(response))
        data = response.json()
        if provider.name == "cloudflare":
            if data.get("success") is not True:
                raise ProviderError("Cloudflare catalog unsuccessful")
            return {row.get("name") for row in data.get("result", [])
                    if isinstance(row, dict) and row.get("name") == provider.model}
        for item in data.get("models" if provider.name == "gemini" else "data", []):
            if not isinstance(item, dict):
                continue
            if provider.name == "gemini" and "generateContent" not in item.get("supportedGenerationMethods", []):
                continue
            model = str(item.get("name") if provider.name == "gemini" else item.get("id") or "")
            ids.add(model.removeprefix("models/"))
        token = data.get("nextPageToken")
        if not token:
            return ids
    raise ProviderError("model catalog pagination incomplete")


def _validate_route(provider, fixture, validate, deadline, tries, *, collect_trace=False):
    traces = []
    started = time.monotonic()
    try:
        draft, facts = validate(provider, fixture, tries=tries, deadline=deadline,
                                max_attempt_seconds=PROBE_SECONDS,
                                **({"record_run": traces.append} if collect_trace else {}))
        passed = isinstance(draft, dict) and draft.get("status") in {"publish", "publish_brief"} and bool(facts)
        failure = None if passed else "probe_rejected"
        diagnostic = "" if passed else "fixed source did not produce a publishable article"
    except Exception as exc:
        failure, diagnostic = classify_failure(exc), safe_failure_message(str(exc))
    return provider, failure, diagnostic, traces, time.monotonic() - started


def _repeated_failures(now):
    """A soft delay only. Never admit a route based on usage history."""
    ledger = load_json(HEALTH_PATH.with_name("usage.json"), {})
    runs = ledger.get("recentRuns") if isinstance(ledger, dict) else None
    history = {}
    for run in runs if isinstance(runs, list) else ():
        if not isinstance(run, dict) or run.get("workflow") != "provider_probe":
            continue
        label = run.get("finalModel")
        if not isinstance(label, str):
            continue
        try:
            checked = parse_iso(run["startedUtc"])
            if timedelta(0) <= now - checked < timedelta(hours=12):
                history.setdefault(label, []).append((checked, run.get("result") == "probe_failed"))
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
    delayed = set()
    for label, rows in history.items():
        rows.sort(reverse=True)
        if (len(rows) >= 2 and rows[0][1] and rows[1][1]
                and now - rows[0][0] < timedelta(hours=6)):
            delayed.add(label)
    return delayed


def prepare_routes(providers, now, validate, *, force=False, time_budget=None, parallel=False,
                   recovering=False):
    candidates = [provider for provider in providers
                  if model_route_allowed(provider.name, provider.model)]
    # This hosted NIM fallback receives exactly the same catalog and publication
    # gates as configured routes. Never add subscription/pay-per-call services.
    if (model_route_allowed("nvidia", FALLBACK_MODEL)
            and any(p.name == "nvidia" and getattr(p, "requires_verification", False)
                    for p in candidates)
            and not any(p.name == "nvidia" and p.model == FALLBACK_MODEL
                        for p in candidates)):
        extra = NvidiaProvider(FALLBACK_MODEL)
        index = next((i for i, p in enumerate(candidates) if p.name == "openai"), len(candidates))
        candidates.insert(index, extra)
    providers[:] = candidates  # include every attempted route in usage accounting
    fixture = load_json(FIXTURE_PATH, {})
    if not isinstance(fixture, dict) or not fixture.get("items"):
        raise ValueError("missing public provider probe fixture")
    admitted, catalogs, blocked = [], {}, {}
    previous = load_routes()
    verified_hosts = {
        provider.name for provider in candidates
        if is_free_provider(provider)
        and getattr(provider, "requires_verification", False)
        and (row := previous.get(provider.label)) is not None
        and row.get("status") == "verified"
        and parse_iso(row["untilUtc"]) > now
    }
    routine_probe_run = time_budget is not None and not force
    # Hourly drafting already has a qualified route to use. Spend at most one
    # full verification slot on other candidates this run; full/forced
    # qualification runs without a cached route retain their larger budget.
    # After a stalled run, a cached model is not proof the service can draft.
    # Keep shorter fallback attempts enabled until a fresh route qualifies.
    routine_short_budget = routine_probe_run and bool(verified_hosts) and not recovering
    # Even after a stall, a previously qualified model can draft while
    # another host is tested within one slot. Preserve the full recovery
    # budget only when no qualified free route remains.
    if routine_probe_run and verified_hosts:
        time_budget = min(time_budget, ROUTINE_PROBE_BUDGET_SECONDS)
    deadline = time.monotonic() + time_budget if time_budget is not None else float("inf")
    deferred = 0
    # Probe untested/oldest routes first so early timeouts cannot starve new
    # candidates. Cached admissions still keep the configured drafting order.
    probe_order = (sorted(candidates, key=lambda p: previous.get(p.label, {}).get("checkedUtc") or "")
                   if time_budget is not None else candidates)
    pending = []
    for provider in probe_order:
        if not is_free_provider(provider) or not getattr(provider, "requires_verification", False):
            admitted.append(provider)
            continue
        row = previous.get(provider.label)
        if not force and row and parse_iso(row["untilUtc"]) > now:
            if row["status"] == "verified":
                if provider.name == "gemini" and row.get("schemaMode") in {"native", "prompt"}:
                    provider.json_schema_mode = row["schemaMode"]
                admitted.append(provider)
            else:
                print(f"free-probe: {provider.label} waiting until {row['untilUtc']}")
            continue
        pending.append(provider)

    # With two independently qualified hosts, defer optional discovery for
    # at most six hours after a pass. Never extend a lease, admit an unchecked
    # model, or reduce recovery, forced or near-expiry validation coverage.
    if routine_probe_run and pending and not recovering and len(verified_hosts) >= 2:
        window = timedelta(hours=6)
        durable_hosts = {p.name for p in admitted if p.name in verified_hosts
                         and getattr(p, "requires_verification", False)
                         and parse_iso(previous[p.label]["untilUtc"]) > now + window}
        if len(durable_hosts) >= 2 and any(
                p.name in durable_hosts and getattr(p, "requires_verification", False)
                and parse_iso(previous[p.label]["untilUtc"]) > now + timedelta(hours=18)
                for p in admitted):
            print(f"free-probe: deferred {len(pending)} optional checks; two verified hosts")
            pending.clear()

    if routine_probe_run and pending:
        # Spend scarce generation slots on prospects before repeated failures.
        # With a working route, defer those optional checks. On an outage,
        # still try them if healthier alternatives have not qualified.
        delayed = _repeated_failures(now)
        if verified_hosts and not recovering:
            keep = [p for p in pending if p.label not in delayed
                    or p.label not in previous or previous[p.label]["status"] == "verified"]
            if len(keep) != len(pending):
                print(f"free-probe: postponed {len(pending) - len(keep)} repeatedly failing routes")
            pending = keep
        else:
            pending.sort(key=lambda p: p.label in delayed)

    if recovering and routine_probe_run:
        # Keep oldest-first within each tier. Give a second host a slot even
        # when several models on one API have expired together.
        pending.sort(key=lambda p: p.name in verified_hosts)
        if pending:
            second = next((i for i, p in enumerate(pending) if p.name != pending[0].name), None)
            if second is not None:
                pending.insert(1, pending.pop(second))

    def next_check(other_than=None):
        nonlocal deferred
        while pending:
            if pending[0].name == other_than:
                return None
            provider = pending.pop(0)
            if provider.name in blocked:
                record(provider.label, failure=blocked[provider.name], diagnostic="platform cooldown", now=now)
                continue
            catalog_key = provider.label if provider.name == "cloudflare" else provider.name
            minimum_slot = PROBE_SECONDS if routine_short_budget else 30
            if deadline - time.monotonic() < minimum_slot:
                deferred += 1
                continue
            # Cloudflare's query returns only the requested model.
            if catalog_key not in catalogs:
                catalog_started = time.monotonic()
                catalog_allowance = deadline - catalog_started
                if routine_short_budget:
                    catalog_allowance = min(
                        catalog_allowance, ROUTINE_PROBE_MARGIN_SECONDS)
                catalog_deadline = catalog_started + catalog_allowance
                try:
                    with draft_timeout(catalog_allowance):
                        catalogs[catalog_key] = catalog(provider)
                except (ProviderError, ValueError, TypeError) as exc:
                    # Some services deny catalog access while allowing inference.
                    catalogs[catalog_key] = None
                    print(f"free-probe: {provider.name} catalog unavailable: {safe_failure_message(exc)}")
                except Exception as exc:
                    # A short routine allowance must never turn a truncated
                    # catalog lookup into a route failure or cooldown.
                    if (routine_short_budget
                            and (time.monotonic() >= catalog_deadline
                                 or deadline - time.monotonic() < PROBE_SECONDS)):
                        deferred += 1
                        print(f"free-probe: deferred {provider.label}; no full verification slot remains")
                        continue
                    apply_result(provider, classify_failure(exc), safe_failure_message(str(exc)))
                    continue
            ids = catalogs[catalog_key]
            if ids is not None and provider.model not in ids:
                record(provider.label, failure="model_unavailable", diagnostic="model absent from account catalog", now=now)
                print(f"free-probe: {provider.label} unavailable in account catalog")
                continue
            started = time.monotonic()
            # Do not start a validation whose aggregate deadline is shorter
            # than its normal 180-second slot. Unchecked candidates stay
            # unrecorded and receive oldest-first priority on the next run.
            minimum_validation = PROBE_SECONDS if routine_short_budget else 30
            if deadline - started < minimum_validation:
                deferred += 1
                continue
            return provider

    def apply_result(provider, kind, diagnostic):
        nonlocal routine_short_budget, deadline
        if kind is None:
            record(provider.label, passed=True, now=now,
                   schema_mode=getattr(provider, "json_schema_mode", None))
            admitted.append(provider)
            print(f"free-probe: {provider.label} publication checks passed")
            if routine_probe_run and not routine_short_budget:
                # Once an ordinary run has a verified free route, stop optional
                # checks for this hour. Remaining candidates keep their state
                # and rotate ahead of recently checked routes next time.
                routine_short_budget = True
                deadline = min(deadline, time.monotonic())
        else:
            if kind == "auth" or (kind == "quota" and provider.name not in MODEL_QUOTA_PROVIDERS):
                import provider_health
                provider_health.mark_failure(provider.name, kind, now)
                blocked[provider.name] = kind
                admitted[:] = [candidate for candidate in admitted if candidate.name != provider.name]
            record(provider.label, failure=kind, diagnostic=diagnostic, now=now)
            print(f"free-probe: {provider.label} failed: {diagnostic}")

    def arguments(provider):
        # A stalled writer may have no admitted route left to repair a draft.
        # Let validation feedback use the remainder of the same probe slot.
        default_tries = 2 if recovering and routine_probe_run else 1
        tries = getattr(provider, "validation_attempts", default_tries) if time_budget is not None else 2
        allowance = PROBE_SECONDS if time_budget is not None else tries * PROBE_SECONDS
        return provider, fixture, validate, min(deadline, time.monotonic() + allowance), tries

    with ExitStack() as stack:
        pool = None
        while (first := next_check()) is not None:
            other = None
            future = None
            # Only overlap independent accounts when two full validation slots
            # fit. A single host still observes auth and quota failures in order.
            if (parallel and time_budget is not None and pending and pending[0].name != first.name
                    and deadline - time.monotonic() >= 2 * PROBE_SECONDS):
                other = next_check(other_than=first.name)
                if other is not None:
                    if deadline - time.monotonic() < 2 * PROBE_SECONDS:
                        pending.insert(0, other)
                    else:
                        try:
                            if pool is None:
                                pool = stack.enter_context(ProcessPoolExecutor(1, mp_context=get_context("spawn")))
                            pair_started = time.monotonic()
                            future = pool.submit(_validate_route, *arguments(other), collect_trace=True)
                        except (RuntimeError, OSError) as exc:
                            parallel = False
                            pending.insert(0, other)
                            print(f"free-probe: using serial checks ({type(exc).__name__})")
            _, failure, diagnostic, _, first_seconds = _validate_route(*arguments(first))
            apply_result(first, failure, diagnostic)
            if future is not None:
                # Workers run signal-based request deadlines on their main
                # thread. Only the parent persists route state and usage.
                try:
                    finished, failure, diagnostic, traces, other_seconds = future.result()
                except Exception as exc:
                    # An interrupted or unserializable probe cannot admit the
                    # route. Leave it eligible for a fresh check next round.
                    parallel = False
                    deadline -= PROBE_SECONDS
                    print(f"free-probe: worker failed for {other.label} ({type(exc).__name__})")
                    continue
                other.__dict__.update(vars(finished))
                import usage
                for trace in traces:
                    usage.record_run(trace)
                apply_result(other, failure, diagnostic)
                # Charge both calls against the original aggregate time budget.
                overlap = first_seconds + other_seconds - (time.monotonic() - pair_started)
                deadline -= max(0, overlap)
    if deferred:
        print(f"free-probe: deferred {deferred} unchecked routes to the next hourly run")
    admitted_labels = {provider.label for provider in admitted}
    return [provider for provider in candidates if provider.label in admitted_labels]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    import write
    import usage
    from providers import build_providers
    providers = [p for p in build_providers() if is_free_provider(p)]
    try:
        admitted = prepare_routes(providers, now_utc(), write._probe_draft, force=args.force)
    finally:
        usage.record_providers(providers)
    print(f"free-probe: verified {len(admitted)} of {len(load_routes())} routes")
    if not admitted:
        print("::warning::No free route passed publication checks; news stays queued")


if __name__ == "__main__":
    main()
