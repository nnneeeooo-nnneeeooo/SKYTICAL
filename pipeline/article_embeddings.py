"""Build related-story links from cached embeddings of published articles."""
from __future__ import annotations

import hashlib
import math
import os
import time
import re
from collections import defaultdict
from datetime import timedelta

import requests

from common import ROOT, load_json, save_json


MODEL = "gemini-embedding-2"
DIMENSIONS = 768
CACHE_PATH = ROOT / ".cache" / "skytical" / "article-embeddings.json"
RECENT_LIMIT = 240
REFRESH_LIMIT = 48
SIMILARITY_FLOOR = 0.73
ENDPOINT = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:embedContent"


def _article_text(article):
    parts = []
    for lang in article["available_languages"]:
        localized = article[lang]
        parts.extend((localized["title"][:160], localized["summary"][:220]))
    return "task: sentence similarity | query: " + " ".join(filter(None, parts))


def _unit_vector(values):
    if not isinstance(values, list) or len(values) != DIMENSIONS:
        return None
    if any(type(value) not in (float, int) or not math.isfinite(value) for value in values):
        return None
    scale = math.hypot(*values)
    if not scale or not math.isfinite(scale):
        return None
    return [value / scale for value in values]


def _load_cache(path):
    data = load_json(path, {})
    if (isinstance(data, dict) and data.get("model") == MODEL
            and isinstance(data.get("entries"), dict)):
        return data["entries"]
    return {}


def _refresh_embeddings(documents, vectors, key):
    missing = {fingerprint: text for _, fingerprint, text in documents
               if fingerprint not in vectors}
    if not missing:
        return
    deadline = time.monotonic() + 60
    with requests.Session() as session:
        session.headers["x-goog-api-key"] = key
        for fingerprint, text in list(missing.items())[:REFRESH_LIMIT]:
            if time.monotonic() >= deadline:
                break
            try:
                response = session.post(ENDPOINT, timeout=(5, 12), allow_redirects=False, json={
                    "content": {"parts": [{"text": text}]},
                    "outputDimensionality": DIMENSIONS,
                })
                if response.status_code != 200:
                    print(f"build: {MODEL} refresh stopped (HTTP {response.status_code})")
                    break
                payload = response.json()
                values = _unit_vector(payload["embedding"]["values"])
            except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
                print(f"build: {MODEL} refresh stopped ({type(exc).__name__})")
                break
            if values is None:
                print(f"build: {MODEL} refresh stopped (invalid embedding)")
                break
            vectors[fingerprint] = [round(value, 7) for value in values]


def related_articles(articles, *, refresh=False, cache_path=None):
    """Return article IDs ranked by similarity, with no reader-time API calls."""
    path = CACHE_PATH if cache_path is None else cache_path
    recent = [article for article in articles
              if article["article_format"] not in {"announcement", "roundup"}][:RECENT_LIMIT]
    documents = []
    for article in recent:
        content = _article_text(article)
        fingerprint = hashlib.sha256(content.encode("utf-8")).hexdigest()
        documents.append((article["id"], fingerprint, content))

    cached = _load_cache(path)
    vectors = {
        fingerprint: cached[fingerprint] for _, fingerprint, _ in documents
        if fingerprint in cached and _unit_vector(cached[fingerprint]) is not None
    }
    key = os.environ.get("GEMINI_API_KEY") if refresh else None
    if key or cached:
        if key:
            _refresh_embeddings(documents, vectors, key)
        if key and vectors != cached:
            save_json(path, {"model": MODEL, "entries": vectors})
        print(f"build: {MODEL} related stories coverage: {len(vectors)}/{len(documents)}")

    candidates = [(article_id, vectors[fingerprint]) for article_id, fingerprint, _ in documents
                  if fingerprint in vectors]
    scores = {article_id: [] for article_id, _ in candidates}
    for i, (left_id, left_vector) in enumerate(candidates):
        for j in range(i + 1, len(candidates)):
            right_id, right_vector = candidates[j]
            similarity = math.sumprod(left_vector, right_vector)
            if similarity >= SIMILARITY_FLOOR:
                scores[left_id].append((-similarity, right_id))
                scores[right_id].append((-similarity, left_id))
    return {article_id: [neighbor for _, neighbor in sorted(matches)]
            for article_id, matches in scores.items() if matches}


def rank_coverage(articles, semantic):
    """Supplement cached matches with specific shared headline terms, offline."""
    by_id = {}
    terms = {}
    index = defaultdict(set)
    ignored = {"airlines", "airline", "airways", "flight", "flights", "airport",
               "aircraft", "aviation", "airbus", "boeing", "after", "from", "with",
               "will", "first", "more", "over", "into", "this", "year", "international"}
    for row in articles:
        if row["article_format"] in {"announcement", "roundup"}:
            continue
        key = row["id"]
        by_id[key] = row
        headline = (row.get("en") or {}).get("title", "").casefold()
        terms[key] = set(re.findall(r"\b[a-z0-9][a-z0-9-]{3,}\b", headline)) - ignored
        for term in terms[key]:
            index[term].add(key)

    ranked = {}
    for key, row in by_id.items():
        # Avoid a corpus-wide comparison for generic terms and airline names.
        matches = semantic.get(key, [])
        candidates = set(matches)
        for word in terms[key]:
            if len(index[word]) <= 50:
                candidates.update(index[word])
        scores = []
        for other in candidates - {key}:
            peer = by_id.get(other)
            if not peer or abs(row["news_dt"] - peer["news_dt"]) > timedelta(days=90):
                continue
            common = terms[key] & terms[other]
            specific = {term for term in common if len(index[term]) <= 50}
            if other not in matches and (len(specific) < 2 or row["cat"] != peer["cat"]):
                continue
            airlines = set(row["airline_entities"]) & set(peer["airline_entities"])
            if airlines and not (common - set(" ".join(airlines).casefold().split())):
                continue
            same_number = any(re.fullmatch(r"[a-z]{2}\d{2,4}", term) for term in specific)
            # Match the whole designator, including variant suffixes and hyphenated prefixes.
            model = any(re.fullmatch(r"(?:[a-z]{1,3}-?\d{2,4}|[237]\d{2})[a-z]?(?:-[a-z0-9]+)*", term)
                        for term in common)
            if other not in matches and not (airlines or same_number or model):
                continue
            scores.append((same_number, bool(airlines), model, len(specific),
                           -matches.index(other) if other in matches else -1000,
                           peer["news_dt"], other))
        ranked[key] = [score[-1] for score in sorted(scores, reverse=True)]
    return ranked
