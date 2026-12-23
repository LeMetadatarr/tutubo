"""Thin innertube API client — search endpoint only.

Wraps the unauthenticated `/youtubei/v1/search` endpoint. Set
``TUTUBO_RECORD_DIR`` to capture raw responses as JSON fixtures.
"""
from __future__ import annotations

import json
import logging
import os
import pathlib
import re
from http.client import HTTPException
from typing import Optional
from urllib import error as urllib_error, parse, request as urllib_request

from tutubo import backoff
from tutubo.errors import (CALLER_ERRORS, HTTP_ERRORS, REQUEST_ERRORS, Unavailable, also, carried, json_of,
                           not_json, refused, status_of, too_large)

logger = logging.getLogger(__name__)

_RECORD_DIR = os.environ.get("TUTUBO_RECORD_DIR")


def _save_fixture(slug: str, result: dict) -> None:
    """Write a raw API response to TUTUBO_RECORD_DIR as a JSON fixture."""
    out = pathlib.Path(_RECORD_DIR)
    out.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w\-]", "_", slug)[:80]
    path = out / f"{safe}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    logger.info("fixture saved: %s", path)


_BASE_URL = "https://www.youtube.com/youtubei/v1"
_API_KEY = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"
_CONTEXT = {
    "client": {
        "clientName": "WEB",
        "clientVersion": "2.20200720.00.02",
    }
}
_HEADERS = {
    "Content-Type": "application/json",
    "User-Agent": "Mozilla/5.0",
}


def _no_answer(error: BaseException) -> Exception:
    """The error for a request of a session that got no answer."""
    exc = also(Unavailable, RuntimeError)(f"Network error calling YouTube API: {error}")
    exc.response, exc.request = getattr(error, "response", None), getattr(error, "request", None)
    return exc


def _post(endpoint: str, params: dict, body: dict, session: Optional[object] = None, timeout: float = 30) -> dict:
    """POST to a YouTube innertube endpoint and return the parsed JSON response.

    Without ``session`` this uses stdlib ``urllib.request`` directly, so
    ``TUTUBO_TRANSPORT`` has no effect on the call. With a ``requests``-style
    ``session`` the request goes through it (e.g. one pinned to an IP family).
    """
    backoff.check("search")
    url = f"{_BASE_URL}/{endpoint}?{parse.urlencode(params)}"
    data = json.dumps(body).encode()
    what = f"YouTube API {endpoint}"
    if session is not None:
        resp = None
        try:
            resp = session.post(url, data=data, headers=_HEADERS, timeout=timeout)
            resp.raise_for_status()
            result = resp.json()
        except CALLER_ERRORS as e:
            raise RuntimeError(f"{what}: {e}") from e
        except HTTP_ERRORS as e:
            reply = getattr(e, "response", None)
            code = status_of(e)
            if not code:  # the transfer failed: no status, or a cut reply
                backoff.failed("search", "network error")
                raise _no_answer(e) from e
            backoff.failed("search", f"HTTP {code}")
            raise refused(what, code, getattr(reply, "headers", None), getattr(reply, "text", ""),
                          RuntimeError, response=reply, original=e) from e
        except REQUEST_ERRORS + (ValueError, RuntimeError) as e:
            if isinstance(e, json.JSONDecodeError) and resp is not None:
                error = not_json(what, e, resp.text, RuntimeError)
                if isinstance(error, Unavailable):
                    error.status = getattr(resp, "status_code", None)
                raise error from e
            if isinstance(e, RecursionError) or (isinstance(e, ValueError) and resp is not None):
                raise too_large(what, e) from e
            if status_of(e):  # a raise_for_status hook of the session
                backoff.failed("search", f"HTTP {status_of(e)}")
                raise refused(what, status_of(e), getattr(e.response, "headers", None),
                              getattr(e.response, "text", ""), RuntimeError, response=e.response, original=e) from e
            if isinstance(e, RuntimeError):  # a challenge that the transport cannot pass
                raise carried(Unavailable, e, f"Network error calling YouTube API: {e}") from e
            raise _no_answer(e) from e
    else:
        req = urllib_request.Request(url, data=data, headers=_HEADERS, method="POST")
        try:
            with urllib_request.urlopen(req, timeout=timeout) as resp:
                body_read = resp.read()
        except urllib_error.HTTPError as e:
            backoff.failed("search", f"HTTP {e.code}")
            try:  # a block page says so
                text = e.read().decode("utf-8", "replace") if e.fp else ""
            except (OSError, HTTPException):
                text = ""  # the status decides
            raise refused(what, e.code, e.headers, text, RuntimeError) from e
        except urllib_error.URLError as e:
            raise also(Unavailable, RuntimeError)(f"Network error calling YouTube API: {e.reason}") from e
        except (OSError, HTTPException) as e:  # a time limit or a cut reply while the body is read
            raise carried(Unavailable, e, f"{what}: {type(e).__name__}") from e
        result = json_of(what, body_read.decode("utf-8", "replace"))
    backoff.after_success("search")
    if _RECORD_DIR:
        query = body.get("query") or params.get("query") or body.get("continuation", "continuation")
        safe = re.sub(r"[^\w]", "_", query.lower())[:60]
        _save_fixture(f"{endpoint}_{safe}", result)
    return result


def search(query: str, continuation: Optional[str] = None,
           session: Optional[object] = None, timeout: float = 30) -> dict:
    """Call the innertube search endpoint and return the raw JSON."""
    params = {"key": _API_KEY, "contentCheckOk": True, "racyCheckOk": True}
    body: dict = {"context": _CONTEXT}
    if continuation:
        body["continuation"] = continuation
    else:
        body["query"] = query
        params["query"] = query
    kwargs: dict = {}
    if session is not None:
        kwargs["session"] = session
    if timeout != 30:
        kwargs["timeout"] = timeout
    return _post("search", params, body, **kwargs)
