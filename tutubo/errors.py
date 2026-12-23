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

    def __init__(self, message: str, *, status: int = 404, response=None, request=None) -> None:
        super().__init__(message)
        # set here: the constructor of another transport's error would clear them
        self.status, self.response, self.request = status, response, request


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


def _restore(kind: type, bases: tuple, args: tuple) -> BaseException:
    """An unpickled or copied error of the class that :func:`also` makes. No
    constructor runs: the state that follows sets the attributes."""
    cls = also(kind, *bases)
    # Unavailable and NotFound are OSError in memory, the others take their own
    exc = (OSError if issubclass(cls, OSError) else cls).__new__(cls)
    exc.args = args
    return exc


@lru_cache(maxsize=None)
def also(kind: type, *bases: type) -> type:
    """*kind* as a subclass of *bases* too, so ``except`` for one catches it."""
    def reduce(self):
        return _restore, (kind, bases, self.args), self.__dict__

    return type(kind.__name__, (kind, *bases), {"__reduce__": reduce})


def carried(kind: type, error: BaseException, message: str) -> Exception:
    """*message* as *kind* that is also the class of *error*, with its
    attributes. The constructor of that class is not run: it can need more than
    a message."""
    cls = also(kind, type(error))
    exc = OSError.__new__(cls)
    exc.args = (message,)
    exc.__dict__.update({"response": None, "request": None, **error.__dict__})
    exc.status = exc.retry_after = None
    return exc


def not_json(what: str, error: json.JSONDecodeError, text: str, *bases: type) -> Exception:
    """The error for a reply that is not the JSON that the call expects."""
    block = is_block_page(text)
    kind = Unavailable if block else UnreadableReply
    message = f"{what}: {'a block page' if block else 'not JSON'}"
    cls = also(kind, *bases, type(error))
    exc = (OSError if issubclass(cls, OSError) else cls).__new__(cls)
    # sets args and the text that str() gives, with the place in the reply
    json.JSONDecodeError.__init__(exc, message, error.doc, error.pos)
    exc.response = exc.request = None
    if block:
        exc.status = exc.retry_after = None
    return exc


def _retry_after(headers) -> Optional[float]:
    value = str((headers or {}).get("Retry-After") or "").strip()
    if value.isdecimal():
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
    if status in (404, 410) and item:
        return also(NotFound, error)(message, status=status, response=response)
    if status == 400:  # the request was refused, not the service that is out
        exc = also(UnreadableReply, error)(message)
        exc.status, exc.response = status, response
        return exc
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
        raise not_json(what, exc, text) from exc
