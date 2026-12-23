"""Each raised error is complete: the classes and attributes of the error it stands for, and it copies."""
import copy
import http.client
import io
import json
import pickle
import urllib.error
from http.client import IncompleteRead

import pytest
import requests

from tutubo import _innertube, arr, channel, errors
from tutubo import captions as captions_module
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
    for module in (channel, _innertube, captions_module):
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


def hooked(status, kind=requests.HTTPError):
    """The error that a ``raise_for_status`` hook of a session raises, with its reply."""
    return kind(f"{status} from the hook", response=Reply(status))


@pytest.mark.parametrize("error", [requests.HTTPError, CurlHTTPError])
@pytest.mark.parametrize("call, status, kind", [
    (videos, 404, errors.NotFound), (videos, 429, errors.Unavailable), (playlist, 403, errors.AccessDenied),
    (search, 429, errors.Unavailable), (captions, 429, errors.Unavailable),
])
def test_an_error_with_a_reply_keeps_it(call, status, kind, error):
    raised = hooked(status, error)
    exc = check(call, raised, [kind], status)
    assert exc.response is raised.response


@pytest.mark.parametrize("call", [videos, search, captions])
def test_too_many_redirects_keeps_its_reply_and_has_no_status(call):
    raised = hooked(302, requests.TooManyRedirects)
    exc = check(call, raised, [errors.Unavailable])
    assert exc.response is raised.response


@pytest.mark.parametrize("error", errors.CALLER_ERRORS if hasattr(errors, "CALLER_ERRORS")
                         else (requests.exceptions.InvalidURL,))
@pytest.mark.parametrize("call, old", [
    (videos, None), (playlist, None), (search, RuntimeError), (captions, CaptionError)])
def test_a_malformed_address_or_header_is_no_outage(call, old, error):
    raised = error("bad")
    with pytest.raises(old or error) as err:
        call(raised)
    assert not isinstance(err.value, errors.Unavailable)
    assert old or err.value is raised


@pytest.mark.parametrize("body", ["9" * 5000, RecursionError("too deep")])
def test_a_reply_that_python_cannot_hold_is_unreadable(body):
    answer = Reply(200, body)
    if isinstance(body, RecursionError):  # the depth that raises differs between Python versions
        def too_deep():
            raise body
        answer.json = too_deep
    exc = check(search, answer, [errors.UnreadableReply, RuntimeError])
    assert not isinstance(exc, errors.Unavailable) and len(str(exc)) < 300
    if isinstance(body, str):
        with pytest.raises(errors.UnreadableReply):
            errors.json_of("x", body)


def test_a_missing_page_keeps_its_request():
    answer = Reply(404, "no")
    answer.request = object()
    assert check(videos, answer, [errors.NotFound], 404).request is answer.request


def test_an_error_number_stays(monkeypatch):
    def reset(*a, **kw):
        raise ConnectionResetError(104, "reset")

    monkeypatch.setattr(_innertube.urllib_request, "urlopen", reset)
    with pytest.raises(errors.Unavailable) as err:
        YoutubeSearch("x").fetch_query()
    exc = err.value
    for other in (exc, pickle.loads(pickle.dumps(exc)), copy.copy(exc), copy.deepcopy(exc)):
        assert other.errno == 104 and str(other) == "YouTube API search: ConnectionResetError"


def test_a_class_joined_twice_is_copied():
    exc = errors.also(errors.Unavailable, errors.also(errors.UnreadableReply, ValueError))("x")
    for other in (pickle.loads(pickle.dumps(exc)), copy.deepcopy(exc)):
        assert type(other) is type(exc) and isinstance(other, ValueError)


def test_classes_that_python_cannot_join_give_the_plain_class():
    assert errors.also(errors.Unavailable, bool) is errors.Unavailable


def test_a_key_is_not_logged(caplog):
    with caplog.at_level("DEBUG"):
        arr._read_pause("http://127.0.0.1:1", "s3cret\n", "search", 1, [])
    assert "s3cret" not in caplog.text and caplog.text


@pytest.mark.parametrize("text, kind", [(BLOCK, errors.Unavailable), ("no", errors.AccessDenied)])
def test_a_refused_search_without_a_session_reads_the_page(monkeypatch, text, kind):
    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, io.BytesIO(text.encode()))

    monkeypatch.setattr(_innertube.urllib_request, "urlopen", refuse)
    with pytest.raises(errors.Unavailable) as err:
        YoutubeSearch("x").fetch_query()
    assert type(err.value).__mro__[1] is kind and err.value.status == 403


@pytest.mark.parametrize("broken", [http.client.IncompleteRead(b""), TimeoutError(), ConnectionResetError()],
                         ids=lambda e: type(e).__name__)
def test_a_refused_search_with_a_body_that_breaks_keeps_its_class(monkeypatch, broken):
    class Body(io.BytesIO):
        def read(self, *args):
            raise broken

    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, Body())

    monkeypatch.setattr(_innertube.urllib_request, "urlopen", refuse)
    with pytest.raises(errors.AccessDenied) as err:
        YoutubeSearch("x").fetch_query()
    assert err.value.status == 403
