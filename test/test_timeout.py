"""The caller sets the time limit of the requests of a channel, a playlist and a search."""
import json

import pytest

from tutubo import _innertube
from tutubo.channel import Channel, Playlist, PodcastPreview
from tutubo.models import ChannelPreview, PlaylistPreview, RelatedSearch
from tutubo.search import YoutubeSearch, search_yt


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setenv("TUTUBO_BACKOFF", "off")


class Session:
    """Records the time limit of each request."""

    def __init__(self, reply=""):
        self.reply, self.limits = reply, []

    def get(self, *a, timeout=None, **kw):
        self.limits.append(timeout)
        session = self

        class Reply:
            status_code, text = 200, session.reply

            def raise_for_status(self):
                pass

            def json(self):
                return json.loads(self.text)

        return Reply()

    post = get


def channel(session, **kw):
    ch = Channel("https://youtube.com/@x", session=session, **kw)
    ch._ytcfg = {"INNERTUBE_API_KEY": "k"}
    ch._get_html("https://youtube.com/@x")
    ch._continuation_post("t")


def playlist(session, **kw):
    pl = Playlist("https://youtube.com/playlist?list=P", session=session, **kw)
    assert pl.html is not None
    pl._ytcfg = {"INNERTUBE_API_KEY": "k"}
    pl._continuation_post("t")


def search(session, **kw):
    session.reply = "{}"
    YoutubeSearch("x", session=session, **kw).fetch_query()


@pytest.mark.parametrize("call", [channel, playlist, search])
@pytest.mark.parametrize("given, sent", [({}, 30), ({"timeout": 2.5}, 2.5)])
def test_each_request_has_the_time_limit(call, given, sent):
    session = Session()
    call(session, **given)
    assert session.limits and set(session.limits) == {sent}


def test_a_search_without_a_session_has_the_time_limit(monkeypatch):
    limits = []

    def urlopen(req, timeout):
        limits.append(timeout)
        raise TimeoutError

    monkeypatch.setattr(_innertube.urllib_request, "urlopen", urlopen)
    with pytest.raises(TimeoutError):
        YoutubeSearch("x", timeout=2.5).fetch_query()
    assert limits == [2.5]


def test_the_objects_of_a_search_and_of_a_channel_keep_the_time_limit():
    page = {"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": {"sectionListRenderer": {
        "contents": [{"itemSectionRenderer": {"contents": [
            {"channelRenderer": {"channelId": "UC" + "x" * 22, "title": {"simpleText": "c"}}},
            {"playlistRenderer": {"playlistId": "PL1", "title": {"simpleText": "p"}}}]}}]}}}}}
    session = Session()
    s = YoutubeSearch("x", session=session, timeout=2.5)
    s.fetch_query = lambda continuation=None: page
    made = [preview.get() for preview in s.iterate_youtube()]

    ch = Channel("https://youtube.com/@x", session=session, timeout=2.5)
    ch._get_data = lambda url: {}
    ch._extract_playlist_ids = lambda data: (["PL2"], None)
    pod = PodcastPreview("t", "PL3")
    ch._parse_podcast_item = lambda lockup: pod
    ch._get_data = lambda url: {"contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {
        "endpoint": {"commandMetadata": {"webCommandMetadata": {"url": "/@x/podcasts"}}},
        "content": {"richGridRenderer": {"contents": [
            {"richItemRenderer": {"content": {"lockupViewModel": {"contentId": "PL3"}}}}]}}}}]}}}
    made += list(ch._playlist_generator())
    made += [p.get() for p in ch._podcast_generator()]

    assert len(made) == 4
    assert [o._timeout for o in made] == [2.5] * 4


@pytest.mark.parametrize("given, sent", [({}, 30), ({"timeout": 2.5}, 2.5)])
def test_search_yt_takes_the_time_limit(given, sent):
    session = Session('{"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": '
                      '{"sectionListRenderer": {"contents": []}}}}}')
    assert list(search_yt("x", session=session, **given)) == []
    assert session.limits == [sent]


class Old:
    """A class of a caller, or a patch, written without a time limit."""

    made = []

    def __init__(self, url, session=None, family=None, preview=True):
        self.made.append(url)

    def iterate_youtube(self, max_res=-1):
        return iter(())


def test_a_class_without_a_time_limit_still_works(monkeypatch):
    Old.made = []
    for target in ("tutubo.models.Playlist", "tutubo.models.Channel", "tutubo.channel.Playlist",
                   "tutubo.search.YoutubeSearch"):
        monkeypatch.setattr(target, Old)
    monkeypatch.setattr(PlaylistPreview, "playlist_url", "p")
    monkeypatch.setattr(ChannelPreview, "channel_url", "c")
    monkeypatch.setattr(RelatedSearch, "query", "q")
    listing = Channel("https://youtube.com/@x", session=Session())
    listing._get_data = lambda url: {}
    listing._extract_playlist_ids = lambda data: (["L"], None)

    PlaylistPreview({}).get()
    ChannelPreview({}).get()
    RelatedSearch({}).get()
    PodcastPreview("t", "P").get()
    list(listing.playlists)
    list(search_yt("y"))
    assert Old.made == ["p", "c", "q", "https://www.youtube.com/playlist?list=P",
                        "https://www.youtube.com/playlist?list=L", "y"]


@pytest.mark.parametrize("cls", [Channel, Playlist, YoutubeSearch])
def test_an_object_built_without_the_constructor_has_the_default_limit(cls):
    assert cls.__new__(cls)._timeout == 30
