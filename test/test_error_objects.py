"""Each raised error is complete: the classes and attributes of the error it stands for, and it copies."""
import copy
import json
import pickle
from http.client import IncompleteRead

import pytest
import requests

from tutubo import _innertube, channel, errors
from tutubo._utils import ListingError
from tutubo.captions import CaptionError, list_caption_tracks
from tutubo.channel import Channel, Playlist
from tutubo.search import YoutubeSearch

BLOCK = "<html><div id='challenge-form'>Checking your browser</div></html>"


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setenv("TUTUBO_BACKOFF", "off")


class CurlError(Exception):
    """The shape of the errors of ``curl_cffi``: not errors of ``requests``."""

    def __init__(self, msg, code=0, response=None):
        super().__init__(msg)
        self.code, self.response = code, response


class CurlHTTPError(CurlError):
    pass


class NeedsTwo(requests.RequestException):
    def __init__(self, host, port):
        super().__init__(f"{host}:{port}")
        self.host, self.port = host, port


@pytest.fixture(autouse=True)
def _curl(monkeypatch):
    for module in (channel, _innertube):
        monkeypatch.setattr(module, "HTTP_ERRORS", errors.HTTP_ERRORS + (CurlHTTPError,))
        monkeypatch.setattr(module, "REQUEST_ERRORS", errors.REQUEST_ERRORS + (CurlError,))


class Reply:
    def __init__(self, status=200, text="", error=requests.HTTPError):
        self.status_code, self.text, self.error = status, text, error
        self.headers, self.url = {}, "https://www.youtube.com/x"

    def raise_for_status(self):
        if self.status_code >= 400:
            raise self.error(f"{self.status_code} Error", response=self)

    def json(self):
        return json.loads(self.text)


class Session:
    def __init__(self, answer):
        self.answer = answer

    def get(self, *a, **kw):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    post = get


def videos(answer):
    list(Channel("https://youtube.com/@x", session=Session(answer)).videos)


def playlist(answer):
    list(Playlist("https://youtube.com/playlist?list=P", session=Session(answer)).videos)


def search(answer):
    list(YoutubeSearch("x", session=Session(answer)).iterate_videos())


def captions(answer):
    list_caption_tracks("abcdefghijk", session=Session(answer))


def channel_search(answer):
    ch = Channel("https://youtube.com/@x", session=Session(answer))
    ch._first_search_page = lambda url: ([], "t", [])
    ch._ytcfg = {"INNERTUBE_API_KEY": "k"}
    list(ch.search("x"))


def check(call, answer, kinds, status=None):
    with pytest.raises(Exception) as err:
        call(answer)
    exc = err.value
    for kind in kinds:
        assert isinstance(exc, kind), (type(exc).__mro__, kind)
    assert len(exc.args) == 1 and str(exc) and not str(exc).startswith("(")
    assert repr(exc)
    assert getattr(exc, "status", None) == status
    for other in (pickle.loads(pickle.dumps(exc)), copy.copy(exc), copy.deepcopy(exc)):
        assert (type(other), str(other), repr(other), other.args, getattr(other, "status", None)) == (
            type(exc), str(exc), repr(exc), exc.args, status)
    return exc


@pytest.mark.parametrize("error", [requests.HTTPError, CurlHTTPError])
@pytest.mark.parametrize("call, status, kind", [
    (videos, 404, errors.NotFound), (playlist, 404, errors.NotFound), (videos, 410, errors.NotFound),
    (videos, 400, errors.UnreadableReply), (videos, 403, errors.AccessDenied), (videos, 500, errors.Unavailable),
])
def test_an_error_status_keeps_its_reply(call, status, kind, error):
    answer = Reply(status, "no", error)
    exc = check(call, answer, [kind, error], status)
    assert exc.response is answer
    assert isinstance(exc, errors.Unavailable) == (kind in (errors.Unavailable, errors.AccessDenied))


@pytest.mark.parametrize("call", [videos, playlist])
def test_a_request_error_keeps_its_attributes(call):
    assert check(call, CurlError("cut", code=18), [errors.Unavailable, CurlError]).code == 18
    exc = check(call, NeedsTwo("h", 1), [errors.Unavailable, NeedsTwo])
    assert (exc.host, exc.port) == ("h", 1)


def test_a_cut_reply_keeps_what_came(monkeypatch):
    def cut(*a, **kw):
        raise IncompleteRead(b"abc", 7)

    monkeypatch.setattr(_innertube.urllib_request, "urlopen", cut)
    exc = check(lambda _: YoutubeSearch("x").fetch_query(), None, [errors.Unavailable, IncompleteRead])
    assert (exc.partial, exc.expected) == (b"abc", 7)


@pytest.mark.parametrize("text, kind", [("<html>", errors.UnreadableReply), (BLOCK, errors.Unavailable)])
def test_a_reply_that_is_not_json(text, kind):
    exc = check(search, Reply(200, text), [kind, RuntimeError, json.JSONDecodeError],
                200 if kind is errors.Unavailable else None)
    assert exc.args[0].startswith("YouTube API search")

    def continuation(answer):
        pl = Playlist("https://youtube.com/playlist?list=P", session=Session(answer))
        pl._ytcfg = {"INNERTUBE_API_KEY": "k"}
        pl._extract_entries(pl._continuation_post("t"))

    exc = check(continuation, Reply(200, text), [kind, json.JSONDecodeError])
    assert exc.args[0].startswith("playlist continuation") and exc.doc == text


def test_a_block_page_in_a_channel_search():
    check(channel_search, Reply(200, BLOCK), [errors.Unavailable, ListingError])


@pytest.mark.parametrize("call, old", [
    (videos, RuntimeError), (playlist, RuntimeError), (search, RuntimeError), (captions, CaptionError)])
def test_a_challenge_of_the_transport_is_unavailable(call, old):
    check(call, RuntimeError("Cloudflare challenge"), [errors.Unavailable, old])


@pytest.mark.parametrize("status", [0, 200])
@pytest.mark.parametrize("call", [videos, search])
def test_a_transport_error_with_a_reply_is_not_an_http_error(call, status):
    error = CurlHTTPError("cut", response=Reply(status))
    exc = check(call, error, [errors.Unavailable])
    assert f"HTTP {status}" not in str(exc) and "HTTP error" not in str(exc)


def test_a_retry_after_that_is_no_number():
    answer = Reply(429, "no")
    answer.headers = {"Retry-After": "\u00b2"}
    assert check(videos, answer, [errors.Unavailable], 429).retry_after is None
