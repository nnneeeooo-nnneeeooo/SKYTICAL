"""Share HTTP responses, never article-specific photo decisions, within one run."""
from contextlib import contextmanager
from contextvars import ContextVar

from requests.exceptions import RequestException


_responses = ContextVar("photo_responses", default=None)


@contextmanager
def lookup_session():
    cache = {}
    token = _responses.set(cache)
    try:
        yield cache
    finally:
        _responses.reset(token)


def fetch(get, url, **kwargs):
    cache = _responses.get()
    if cache is None:
        return get(url, **kwargs)
    key = (url, tuple(sorted(kwargs.get("params", {}).items())))
    if key not in cache:
        try:
            cache[key] = get(url, **kwargs)
        except (RequestException, OSError) as exc:
            cache[key] = exc
    response = cache[key]
    if isinstance(response, Exception):
        raise response
    return response
