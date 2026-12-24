"""Quarantined TurboRouter OpenAI-compatible adapter.

This is an explicit, synthetic-only preview, NOT a production writer.
Do not add it to model_config, providers._REGISTRY or scheduled news until a
separate review verifies model identity, terms, costs and editorial safety.
"""
from __future__ import annotations

import json
import os
import re
import sys

import requests

ENDPOINT = "https://turborouter.net/v1/chat/completions"
CATALOG_ENDPOINT = "https://turborouter.net/v1/models"
MODEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}\Z")
# Match only the requested standard GPT-6.1 Terra label from an actual catalog.
# Variants, unrelated providers, ambiguous matches and guessed IDs are rejected.
TERRA_61_PATTERN = re.compile(r"(?:openai[/:])?gpt[-_.]?6[.-]1[-_.]?terra\Z", re.I)
MAX_RESPONSE_BYTES = 65536
MAX_TOKENS = 1024
SYSTEM_PROMPT = (
    "Return only a single JSON object with exactly four string fields: "
    "titleZh, bodyZh, titleEn, bodyEn. No Markdown, links or tools. "
    "Keep all facts within the supplied fictional source. "
    "Clearly label each title and every body as fictional test content."
)
USER_PROMPT = (
    "SKYTICAL synthetic integration fixture, not real news: "
    "Test Airline held a fictional training event at Test Airport. "
    "No dates, routes, fatalities, real airlines or airports are provided. "
    "Write short Traditional Chinese and English drafts. "
    "Include the exact label 測試假稿 in titleZh and bodyZh, and "
    "FICTIONAL TEST in titleEn and bodyEn. Do not invent additional facts."
)


class PreviewError(Exception):
    """Safe diagnostic: never include vendor response content or credentials."""


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PreviewError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise PreviewError("non-standard JSON constant")


def _parse_json(raw):
    try:
        return json.loads(raw, object_pairs_hook=_strict_object,
                          parse_constant=_reject_constant)
    except (ValueError, RecursionError, UnicodeError):
        raise PreviewError("invalid JSON") from None


def _validate_draft(raw):
    obj = _parse_json(raw)
    expected = {"titleZh", "bodyZh", "titleEn", "bodyEn"}
    if not isinstance(obj, dict) or set(obj) != expected:
        raise PreviewError("draft schema mismatch")
    for key, content in obj.items():
        marker = "測試假稿" if key.endswith("Zh") else "FICTIONAL TEST"
        if (not isinstance(content, str) or not 0 < len(content) <= 600
                or marker not in content
                or re.search(r"[<>]|(?:https?://|www\.)|\x00", content, re.I)):
            raise PreviewError("invalid synthetic draft field")
    return obj


class TurboRouterPreviewProvider:
    """A bounded, no-tools, no-publication Chat Completions adapter.

    Configuration is intentionally independent of existing production keys.
    A verified zero-charge plan and dedicated upstream hard limit must be
    confirmed *before* the owner enables the preview. Unknown cost => no call.
    """

    def __init__(self, env=None):
        self.env = os.environ if env is None else env
        self.model = self.env.get("TURBOROUTER_MODEL", "")
        self.name = "turborouter-preview"

    def available(self):
        return (
            self.env.get("TURBOROUTER_PREVIEW_ENABLED") == "true"
            and self.env.get("TURBOROUTER_ZERO_CHARGE_VERIFIED") == "true"
            and self.env.get("TURBOROUTER_PROVIDER_HARD_CAP_VERIFIED") == "true"
            and bool(TERRA_61_PATTERN.fullmatch(self.model))
            and bool(self.env.get("TURBOROUTER_API_KEY", "").strip())
        )


    def _request_json(self, *, catalog=False, payload=None):
        """One bounded request to a fixed endpoint; credentials never logged."""
        key = self.env.get("TURBOROUTER_API_KEY", "").strip()
        if not key:
            raise PreviewError("dedicated TURBOROUTER_API_KEY is missing")
        headers = {
            "Authorization": "Bearer " + key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        # No ambient proxy/netrc auth, redirects, tools/functions, retry loop,
        # or automatic format repair. Never forward the raw vendor response.
        try:
            with requests.Session() as session:
                session.trust_env = False
                options = dict(headers=headers, stream=True, timeout=(8, 35),
                               allow_redirects=False, verify=True)
                if catalog:
                    result = session.get(CATALOG_ENDPOINT, **options)
                else:
                    result = session.post(ENDPOINT, json=payload, **options)
                with result as response:
                    if response.status_code != 200:
                        raise PreviewError(f"HTTP {response.status_code}")
                    if "application/json" not in response.headers.get(
                            "Content-Type", "").lower():
                        raise PreviewError("unexpected content type")
                    chunks = bytearray()
                    for chunk in response.iter_content(8192):
                        if len(chunks) + len(chunk) > MAX_RESPONSE_BYTES:
                            raise PreviewError("response exceeds byte limit")
                        chunks.extend(chunk)
                    return _parse_json(bytes(chunks))
        except requests.RequestException as exc:
            raise PreviewError("transport error: " + type(exc).__name__) from None

    def catalog(self):
        """Read only the account's advertised model IDs; never send inference."""
        data = self._request_json(catalog=True)
        if not isinstance(data, dict) or data.get("error"):
            raise PreviewError("unexpected model catalog")
        rows = data.get("data")
        if not isinstance(rows, list) or not 0 < len(rows) <= 500:
            raise PreviewError("unexpected catalog length")
        ids = []
        for row in rows:
            model_id = row.get("id") if isinstance(row, dict) else None
            if not isinstance(model_id, str) or not MODEL_PATTERN.fullmatch(model_id):
                raise PreviewError("unsafe model identifier")
            ids.append(model_id)
        return sorted(set(ids))

    @staticmethod
    def select_terra61(ids):
        matches = [model_id for model_id in ids if TERRA_61_PATTERN.fullmatch(model_id)]
        if len(matches) != 1:
            raise PreviewError("GPT-6.1 Terra missing or ambiguous in advertised catalog")
        return matches[0]

    def draft(self):
        """Send exactly one fixed synthetic fixture, return data for review only."""
        if not self.available():
            raise PreviewError("disabled: explicit zero-charge, hard-cap, model and dedicated key required")
        selected = self.select_terra61(self.catalog())
        if self.model != selected:
            raise PreviewError("confirmed ID does not match the current GPT-6.1 Terra catalog")
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": USER_PROMPT},
            ],
            "max_tokens": MAX_TOKENS,
            "stream": False,
        }
        data = self._request_json(payload=payload)
        if (not isinstance(data, dict) or data.get("error")
                or data.get("model") != self.model):
            raise PreviewError("upstream error or unexpected model label")
        choices = data.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise PreviewError("expected exactly one completion")
        choice = choices[0]
        if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
            raise PreviewError("unfinished or non-text completion")
        message = choice.get("message")
        if (not isinstance(message, dict)
                or message.get("role") != "assistant"
                or any(message.get(field) for field in (
                    "tool_calls", "function_call", "audio", "refusal"))
                or not isinstance(message.get("content"), str)):
            raise PreviewError("non-text or tool-call response")
        return _validate_draft(message["content"])


def main():
    # Catalog is a read-only, authenticated metadata check; no inference,
    # publication or automatic inference on adding a key.
    args = sys.argv[1:]
    if args not in (["catalog"], ["draft"]):
        print("usage: turborouter_preview.py catalog|draft")
        return 2
    provider = TurboRouterPreviewProvider()
    try:
        if args == ["catalog"]:
            ids = provider.catalog()
            for model_id in ids:
                print("advertised model:", model_id)
            selected = provider.select_terra61(ids)
            print("GPT-6.1 Terra exact advertised ID:", selected)
            print("turborouter catalog: metadata only, no inference; "
                  "availability, identity and price not certified")
        else:
            provider.draft()
            print("turborouter preview: one synthetic bilingual JSON passed; "
                  "provider-reported model label matched, identity not independently verified; "
                  "nothing published")
    except PreviewError as exc:
        print("turborouter: blocked (" + str(exc) + ")")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
