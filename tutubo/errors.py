"""The errors of this package.

A failed request or reply raises :class:`NotFound`, :class:`Unavailable` or
:class:`UnreadableReply`. Each error is also an instance of the class of the
library or of the parser that failed, so an ``except`` for that class catches it.
"""
from __future__ import annotations

import json
import time
from email.utils import parsedate_to_datetime
from functools import lru_cache
from typing import Optional

import requests

#: the error classes of the sessions that the package accepts
HTTP_ERRORS: tuple = (requests.HTTPError,)
REQUEST_ERRORS: tuple = (requests.RequestException,)
try:  # curl_cffi sessions raise their own exception hierarchy
    from curl_cffi.requests import exceptions as _cffi_exc

    HTTP_ERRORS += (_cffi_exc.HTTPError,)
    REQUEST_ERRORS += (_cffi_exc.RequestException,)
except ImportError:
    pass

_BLOCK_MARKS = ("challenge-form", "g-recaptcha", "unusual traffic", "confirm you're not a bot",
                "confirm you\u2019re not a bot")


class TutuboError(Exception):
    """Base class of every error that this package raises."""


class NotFound(TutuboError, requests.HTTPError):
    """YouTube answered that the page does not exist."""


class Unavailable(TutuboError, requests.RequestException):
    """No usable answer: time limit, connection, 429, 5xx or a block page."""

    def __init__(self, message: str, *, status: Optional[int] = None, retry_after: Optional[float] = None,
                 response=None, request=None) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.response, self.request = response, request


class AccessDenied(Unavailable):
    """HTTP 401 or 403 without a block page."""


class UnreadableReply(TutuboError, RuntimeError):
    """The parser does not know the reply, or cannot tell a miss from a failure."""


def _restore(kind: type, error: type, args: tuple) -> BaseException:
    """An unpickled error of the class that :func:`also` makes."""
    cls = also(kind, error)
    exc = cls.__new__(cls)
    exc.args = args
    return exc


@lru_cache(maxsize=None)
def also(kind: type, error: type) -> type:
    """*kind* as a subclass of *error* too, so ``except error`` catches it."""
    def reduce(self):
        return _restore, (kind, error, self.args), self.__dict__

    return type(kind.__name__, (kind, error), {"__reduce__": reduce})


def _retry_after(headers) -> Optional[float]:
    value = str((headers or {}).get("Retry-After") or "").strip()
    if value.isdigit():
        return float(value)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError):
        return None


def is_block_page(text: str, address: str = "") -> bool:
    """Whether a page asks for a check or a consent in place of an answer."""
    return ("consent." in address or "/sorry/" in address
            or any(mark in text for mark in _BLOCK_MARKS))


def refused(what: str, status: Optional[int], headers, text: str, error: type, *, item: bool = False,
            response=None) -> Exception:
    """The error for a reply with an HTTP error status. ``item`` says that the
    address names a thing, so that 404 means that it does not exist."""
    message = f"{what}: HTTP {status or 'error'}"
    if status == 404 and item:
        return also(NotFound, error)(message, response=response)
    kind = AccessDenied if status in (401, 403) and not is_block_page(text) else Unavailable
    wait = _retry_after(headers) if status in (429, 503) else None
    return also(kind, error)(message, status=status, retry_after=wait, response=response)


def unreadable(message: str, error: type, text: str = "", info=None) -> Exception:
    """The error for a page that the parser cannot read; ``info`` is its status
    and address. A block page is :class:`Unavailable`."""
    status, address = info or (None, "")
    if is_block_page(text, address or ""):
        return also(Unavailable, error)(message, status=status)
    return also(UnreadableReply, error)(message)


def json_of(what: str, text: str):
    """The JSON of *text*."""
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        if is_block_page(text):
            raise also(Unavailable, json.JSONDecodeError)(f"{what}: a block page") from exc
        error = also(UnreadableReply, json.JSONDecodeError)(f"{what}: not JSON", exc.doc, exc.pos)
        raise error from exc
