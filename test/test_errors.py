"""A failed request or reply raises a class of ``tutubo.errors`` that the caller's old ``except`` still catches."""
import json
import pickle
from urllib import error as urllib_error

import pytest
import requests

import tutubo
from tutubo import _innertube
from tutubo._utils import ListingError, _HTMLParseError
from tutubo.captions import CaptionError, list_caption_tracks
from tutubo.channel import Channel, Playlist
from tutubo.search import YoutubeSearch

BLOCK = ("<html><head><title>Just a moment...</title></head><body>"
         "<div id='challenge-form'>Checking your browser</div></body></html>")
OTHER = "<html><head><title>Welcome</title></head><body><p>Hello</p></body></html>"


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setenv("TUTUBO_BACKOFF", "off")


class Reply:
    def __init__(self, status=200, text="", headers=None, url="https://www.youtube.com/x"):
        self.status_code, self.text, self.headers, self.url = status, text, headers or {}, url

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Error", response=self)

    def json(self):
        try:
            return json.loads(self.text)
        except json.JSONDecodeError as exc:
            raise requests.JSONDecodeError(exc.msg, exc.doc, exc.pos)


class Session:
    def __init__(self, reply):
        self.reply = reply

    def get(self, *a, **kw):
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    post = get


def videos(reply):
    return list(Channel("https://youtube.com/@x", session=Session(reply)).videos)


def playlist(reply):
    return list(Playlist("https://youtube.com/playlist?list=P", session=Session(reply)).videos)


def search(reply):
    return list(YoutubeSearch("x", session=Session(reply)).iterate_videos())


CALLS = pytest.mark.parametrize("call", [videos, playlist, search])


def raised(call, reply):
    with pytest.raises(Exception) as err:
        call(reply)
    return err.value


@CALLS
@pytest.mark.parametrize("failure", [requests.ConnectionError("down"), requests.Timeout("slow"),
                                     requests.exceptions.ChunkedEncodingError("cut")])
def test_a_request_without_a_reply_is_unavailable(call, failure):
    exc = raised(call, failure)
    assert isinstance(exc, tutubo.errors.Unavailable)
    assert (exc.status, exc.retry_after) == (None, None)
    old = RuntimeError if call is search else type(failure)
    assert isinstance(exc, old)


@CALLS
@pytest.mark.parametrize("status, name, retry_after", [
    (429, "Unavailable", 30.0), (500, "Unavailable", None), (503, "Unavailable", 30.0),
    (401, "AccessDenied", None), (403, "AccessDenied", None)])
def test_an_error_status(call, status, name, retry_after):
    exc = raised(call, Reply(status, "no", {"Retry-After": "30"} if retry_after else {}))
    assert isinstance(exc, getattr(tutubo.errors, name))
    assert (exc.status, exc.retry_after) == (status, retry_after)
    assert isinstance(exc, RuntimeError if call is search else requests.HTTPError)


@CALLS
@pytest.mark.parametrize("status", [200, 403])
def test_a_block_page_is_unavailable(call, status):
    exc = raised(call, Reply(status, BLOCK))
    assert isinstance(exc, tutubo.errors.Unavailable)
    assert not isinstance(exc, (tutubo.errors.AccessDenied, tutubo.errors.UnreadableReply))
    assert exc.status == status


def test_a_consent_page_is_unavailable():
    exc = raised(videos, Reply(200, OTHER, url="https://consent.youtube.com/m?x=1"))
    assert isinstance(exc, tutubo.errors.Unavailable) and isinstance(exc, _HTMLParseError)


@CALLS
def test_a_page_of_another_kind_is_unreadable(call):
    exc = raised(call, Reply(200, OTHER))
    assert isinstance(exc, tutubo.errors.UnreadableReply)
    assert isinstance(exc, RuntimeError if call is search else _HTMLParseError)


def test_a_missing_channel_is_not_found():
    exc = raised(videos, Reply(404, "Not Found"))
    assert isinstance(exc, tutubo.errors.NotFound) and isinstance(exc, requests.HTTPError)
    assert not isinstance(exc, tutubo.errors.Unavailable)
    assert isinstance(raised(search, Reply(404, "Not Found")), tutubo.errors.Unavailable)


@pytest.mark.parametrize("text, name", [("<html>", "UnreadableReply"), (BLOCK, "Unavailable")])
def test_a_continuation_that_is_not_json(text, name):
    pl = Playlist("https://youtube.com/playlist?list=P", session=Session(Reply(200, text)))
    pl._ytcfg = {"INNERTUBE_API_KEY": "k"}
    with pytest.raises(getattr(tutubo.errors, name)) as err:
        pl._extract_entries(pl._continuation_post("t"))
    assert isinstance(err.value, ValueError)


@pytest.mark.parametrize("failure, name, old", [
    (urllib_error.HTTPError("u", 429, "no", {"Retry-After": "7"}, None), "Unavailable", RuntimeError),
    (urllib_error.URLError("down"), "Unavailable", RuntimeError),
    (TimeoutError("slow"), "Unavailable", TimeoutError),
])
def test_a_search_without_a_session(monkeypatch, failure, name, old):
    def fail(*a, **kw):
        raise failure

    monkeypatch.setattr(_innertube.urllib_request, "urlopen", fail)
    with pytest.raises(getattr(tutubo.errors, name)) as err:
        _innertube.search("x")
    assert isinstance(err.value, old)


def test_a_caption_request_that_fails():
    with pytest.raises(CaptionError) as err:
        list_caption_tracks("abcdefghijk", session=Session(requests.ConnectionError("down")))
    assert isinstance(err.value, tutubo.errors.Unavailable)


def test_every_error_of_the_package_has_the_base_class():
    from tutubo.backoff import BackedOff
    from tutubo.feed import FeedError
    from tutubo.fetch import FetchError

    for kind in (BackedOff, FeedError, FetchError, CaptionError, ListingError, _HTMLParseError):
        assert issubclass(kind, tutubo.errors.TutuboError), kind


def test_an_error_keeps_its_classes_through_pickle():
    kind = tutubo.errors.also(tutubo.errors.Unavailable, RuntimeError)
    copy = pickle.loads(pickle.dumps(kind("x", status=503, retry_after=2.0)))
    assert isinstance(copy, RuntimeError) and isinstance(copy, tutubo.errors.Unavailable)
    assert (str(copy), copy.status, copy.retry_after) == ("x", 503, 2.0)
