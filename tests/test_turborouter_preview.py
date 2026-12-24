"""TurboRouter preview guards, entirely offline."""
from __future__ import annotations

import json
import unittest
from pathlib import Path
import sys
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import turborouter_preview as adapter

ENV = {
    "TURBOROUTER_PREVIEW_ENABLED": "true",
    "TURBOROUTER_ZERO_CHARGE_VERIFIED": "true",
    "TURBOROUTER_PROVIDER_HARD_CAP_VERIFIED": "true",
    "TURBOROUTER_MODEL": "gpt-6.1-terra",
    "TURBOROUTER_API_KEY": "fake-preview-not-a-real-key",
    "OPENAI_API_KEY": "not-the-preview-key",
    "GITHUB_TOKEN": "do-not-send",
}
DRAFT = {
    "titleZh": "測試假稿：測試活動",
    "bodyZh": "測試假稿：測試航空舉行虛構訓練活動。",
    "titleEn": "FICTIONAL TEST: Training event",
    "bodyEn": "FICTIONAL TEST: Test Airline held a fictional training event.",
}


def completion(*, message=None, finish="stop", model="gpt-6.1-terra"):
    if message is None:
        message = {"role": "assistant", "content": json.dumps(DRAFT)}
    return {"model": model, "choices": [
        {"message": message, "finish_reason": finish},
    ]}


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.patch_session = patch.object(adapter.requests, "Session")
        self.session_factory = self.patch_session.start()
        self.addCleanup(self.patch_session.stop)
        self.session = self.session_factory.return_value.__enter__.return_value
        self.response = self.session.post.return_value.__enter__.return_value
        self.catalog_response = self.session.get.return_value.__enter__.return_value
        self.fixture(completion())
        self.catalog_fixture({"data": [{"id": ENV["TURBOROUTER_MODEL"]}]})

    def fixture(self, data, status=200, content_type="application/json"):
        self.response.status_code = status
        self.response.headers = {"Content-Type": content_type}
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.response.iter_content.return_value = [raw]

    def catalog_fixture(self, data, status=200):
        self.catalog_response.status_code = status
        self.catalog_response.headers = {"Content-Type": "application/json"}
        self.catalog_response.iter_content.return_value = [json.dumps(data).encode()]

    def call(self, env=None):
        return adapter.TurboRouterPreviewProvider(ENV if env is None else env).draft()

    def blocked(self, data, **kwargs):
        self.fixture(data, **kwargs)
        with self.assertRaises(adapter.PreviewError):
            self.call()

    def test_default_and_every_gate_closed(self):
        self.assertFalse(adapter.TurboRouterPreviewProvider({}).available())
        for key in ENV:
            if key in ("OPENAI_API_KEY", "GITHUB_TOKEN"):
                continue
            env = dict(ENV)
            env.pop(key)
            with self.subTest(key=key):
                with self.assertRaises(adapter.PreviewError):
                    self.call(env)
        for invalid in ("unknown model", "https://attacker.invalid?x=y"):
            with self.assertRaises(adapter.PreviewError):
                self.call(dict(ENV, TURBOROUTER_MODEL=invalid))
        self.session_factory.assert_not_called()

    def test_only_dedicated_key_fixed_endpoint_no_tools(self):
        self.assertEqual(DRAFT, self.call())
        self.session.post.assert_called_once()
        args, kw = self.session.post.call_args
        self.assertEqual(args, (adapter.ENDPOINT,))
        self.assertEqual(kw["headers"]["Authorization"], "Bearer " + ENV["TURBOROUTER_API_KEY"])
        self.assertFalse(self.session.trust_env)
        self.assertFalse(kw["allow_redirects"])
        self.assertTrue(kw["verify"])
        self.assertEqual(kw["timeout"], (8, 35))
        self.assertEqual(set(kw["json"]), {"model", "messages", "max_tokens", "stream"})
        self.assertEqual(kw["json"]["max_tokens"], adapter.MAX_TOKENS)
        self.assertEqual(kw["json"]["messages"][1]["content"], adapter.USER_PROMPT)
        self.assertNotIn(ENV["OPENAI_API_KEY"], repr(self.session.post.call_args))
        self.assertNotIn(ENV["GITHUB_TOKEN"], repr(self.session.post.call_args))

    def test_catalog_only_needs_one_secret(self):
        self.catalog_fixture({"data": [{"id": "gpt-6.1-terra"}, {"id": "other-test"},
                               {"id": "gpt-6.1-terra"}]})
        provider = adapter.TurboRouterPreviewProvider(
            {"TURBOROUTER_API_KEY": ENV["TURBOROUTER_API_KEY"]})
        self.assertEqual(provider.catalog(), ["gpt-6.1-terra", "other-test"])
        self.session.get.assert_called_once()
        args, kw = self.session.get.call_args
        self.assertEqual(args, (adapter.CATALOG_ENDPOINT,))
        self.assertFalse(kw["allow_redirects"])
        self.assertEqual(kw["headers"]["Authorization"], "Bearer " + ENV["TURBOROUTER_API_KEY"])
        self.session.post.assert_not_called()
        self.assertFalse(provider.available())

    def test_bad_catalog_or_missing_key_rejected(self):
        with self.assertRaises(adapter.PreviewError):
            adapter.TurboRouterPreviewProvider({}).catalog()
        self.session.get.assert_not_called()
        for data in ({"data": []}, {"data": [{"id": "malicious\n::warning::payload"}]},
                     {"data": [{"id": 42}]}, {"error": "untrusted text"}):
            self.catalog_fixture(data)
            with self.assertRaises(adapter.PreviewError):
                adapter.TurboRouterPreviewProvider(ENV).catalog()
        self.session.post.assert_not_called()

    def test_target_requires_unique_actual_terra_id(self):
        self.assertEqual("openai/gpt-6.1-terra",
            adapter.TurboRouterPreviewProvider.select_terra61(
                ["openai/gpt-6.1-terra", "gpt-6.2-astra"]))
        for ids in (["gpt-6.2-astra"], ["gpt-6.1-terra-discount"],
                    ["gpt-6.1-terra", "openai/gpt-6.1-terra"]):
            with self.subTest(ids=ids):
                self.catalog_fixture({"data": [{"id": i} for i in ids]})
                with self.assertRaises(adapter.PreviewError):
                    self.call()
        self.catalog_fixture({"data": [{"id": "openai/gpt-6.1-terra"}]})
        with self.assertRaises(adapter.PreviewError):
            self.call()
        self.session.post.assert_not_called()

    def test_status_fail_closed_no_retry(self):
        for code in (301, 302, 401, 402, 403, 429, 500):
            with self.subTest(code=code):
                self.session.post.reset_mock()
                self.blocked({"error": "must not be logged"}, status=code)
                self.session.post.assert_called_once()

    def test_reject_tools_and_truncation(self):
        for field in ("tool_calls", "function_call", "audio", "refusal"):
            with self.subTest(field=field):
                self.blocked(completion(message={
                    "role": "assistant", "content": json.dumps(DRAFT), field: {"id": "unexpected"},
                }))
        for finish in ("tool_calls", "function_call", "length", "content_filter"):
            self.blocked(completion(finish=finish))
        self.blocked(completion(model="wrong-model"))
        self.blocked({"model": "gpt-6.1-terra", "choices": []})

    def test_reject_bad_json_schema_and_size(self):
        self.blocked(b"not json")
        self.blocked(b" " * (adapter.MAX_RESPONSE_BYTES + 1))
        self.blocked(completion(), content_type="text/html")
        for raw in (
            "```json\n" + json.dumps(DRAFT) + "\n```",
            json.dumps(dict(DRAFT, tool_calls=[])),
            json.dumps(dict(DRAFT, bodyEn="FICTIONAL TEST <script>")),
            json.dumps(dict(DRAFT, bodyEn="FICTIONAL TEST https://bad.example")),
            json.dumps(dict(DRAFT, bodyEn=4)),
            json.dumps(dict(DRAFT, titleEn="omits marker")),
            json.dumps(DRAFT)[:-1] + ',"bodyEn":"duplicate"}',
        ):
            self.blocked(completion(message={"role": "assistant", "content": raw}))

    def test_transport_error_sanitized_and_no_retry(self):
        self.session.post.side_effect = adapter.requests.RequestException("private fake header")
        with self.assertRaises(adapter.PreviewError) as result:
            self.call()
        self.assertNotIn("private", str(result.exception))
        self.session.post.assert_called_once()


if __name__ == "__main__":
    unittest.main()
