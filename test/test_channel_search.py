"""``Channel.search``, on recorded search pages of one channel."""
import json

import pytest

from tutubo import ListingError
from tutubo.channel import Channel

FIXTURE = "channel_search_horrorbabble_{}"
URL = "https://www.youtube.com/@HorrorBabble/search?query=h.+p.+lovecraft"
PAGE1_IDS = ["2jKcype2Ei4", "Va7WZT1lVsc", "UJDIvebdG8U"]
PAGE2_IDS = ["WBm4JGA8P3c", "NiaUvT-Ayn8"]


class _Resp:
    def __init__(self, text, status_code=200):
        self.text, self.status_code = text, status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise OSError(f"HTTP {self.status_code}")


class _Session:
    def __init__(self, page, more=None):
        self.page, self.more, self.asked = page, more, []

    def get(self, url, **kwargs):
        self.asked.append(url)
        return self.page

    def post(self, url, json=None, **kwargs):
        self.asked.append(json["continuation"])
        return self.more


def _html(data):
    return _Resp(f"<script>var ytInitialData = {json.dumps(data)};</script>"
                 '<script>ytcfg.set({"INNERTUBE_API_KEY": "K"});</script>')


def _search(session, query="h. p. lovecraft"):
    return Channel("https://www.youtube.com/@HorrorBabble", session=session).search(query)


@pytest.fixture
def session(load_fixture):
    return _Session(_html(load_fixture(FIXTURE.format("page1"))),
                    _Resp(json.dumps(load_fixture(FIXTURE.format("page2")))))


def test_results_are_videos_with_their_fields(session):
    video = _search(session)[0]
    assert video.video_id == "2jKcype2Ei4"
    assert video.title == '"The Call of Cthulhu" by H. P. Lovecraft / 2023 Recording + Subtitles'
    assert video.duration_seconds == 5376
    assert (video.view_count, video.published_time) == ("831,738 views", "3y ago")
    assert video.description.startswith("*This is the second HorrorBabble recording")


def test_channel_tags_come_from_the_search_page(load_fixture):
    data = load_fixture(FIXTURE.format("page1"))
    data["metadata"]["channelMetadataRenderer"]["keywords"] = '"weird fiction" horror'
    session = _Session(_html(data))
    assert _search(session)[0].channel_tags == ["weird fiction", "horror"]
    assert session.asked == [URL]


def test_pages_are_fetched_as_they_are_read(session):
    results = iter(_search(session))
    assert session.asked == []
    assert [next(results).video_id for _ in PAGE1_IDS] == PAGE1_IDS
    assert session.asked == [URL]
    assert [v.video_id for v in results] == PAGE2_IDS
    assert session.asked == [URL, "NEXT-PAGE"]


def test_no_match_is_an_empty_list_after_one_request(load_fixture):
    session = _Session(_html(load_fixture(FIXTURE.format("empty"))))
    assert list(_search(session)) == []
    assert len(session.asked) == 1


def test_an_empty_query_sends_no_request(session):
    assert list(_search(session, "  ")) == []
    assert session.asked == []


@pytest.mark.parametrize("page", [_Resp("", 500), _Resp("<html>consent</html>"),
                                  _html({"contents": {}})],
                         ids=["error status", "no data", "no search section"])
def test_a_first_page_that_cannot_be_read_raises(page):
    with pytest.raises(Exception):
        list(_search(_Session(page)))


@pytest.mark.parametrize("more", [_Resp("", 500), _Resp("<html>"), _Resp('{"error": {"code": 400}}')],
                         ids=["error status", "not JSON", "no results"])
def test_a_later_page_that_cannot_be_read_raises(load_fixture, more):
    results = iter(_search(_Session(_html(load_fixture(FIXTURE.format("page1"))), more)))
    assert [next(results).video_id for _ in PAGE1_IDS] == PAGE1_IDS
    with pytest.raises(Exception):
        next(results)


def test_a_result_that_comes_again_on_a_later_page_is_given_once(load_fixture):
    first, second = load_fixture(FIXTURE.format("page1")), load_fixture(FIXTURE.format("page2"))
    repeat = first["contents"]["twoColumnBrowseResultsRenderer"]["tabs"][0]["expandableTabRenderer"][
        "content"]["sectionListRenderer"]["contents"][0]
    second["onResponseReceivedActions"][0]["appendContinuationItemsAction"]["continuationItems"].insert(0, repeat)
    session = _Session(_html(first), _Resp(json.dumps(second)))
    assert [v.video_id for v in _search(session)] == PAGE1_IDS + PAGE2_IDS


def _page(sections):
    return {"contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"expandableTabRenderer": {
        "content": {"sectionListRenderer": {"contents": sections}}}}]}}}


def _section(*results):
    return {"itemSectionRenderer": {"contents": list(results)}}


def _later(items):
    return _Resp(json.dumps({"onResponseReceivedActions": [
        {"appendContinuationItemsAction": {"continuationItems": items}}]}))


ODD = {"no sections": [], "null sections": None, "unknown renderer": [_section({"newThingRenderer": {}})],
       "null contents": [{"itemSectionRenderer": {"contents": None}}], "null result": [_section(None)]}


@pytest.mark.parametrize("sections", ODD.values(), ids=ODD.keys())
def test_an_odd_first_page_is_not_a_page_without_a_match(sections):
    with pytest.raises(ListingError):
        list(_search(_Session(_html(_page(sections)))))


@pytest.mark.parametrize("sections", ODD.values(), ids=ODD.keys())
def test_an_odd_later_page_raises(load_fixture, sections):
    session = _Session(_html(load_fixture(FIXTURE.format("page1"))), _later(sections))
    with pytest.raises(ListingError):
        list(_search(session))


def test_a_page_of_playlists_only_is_a_known_page():
    playlist = {"lockupViewModel": {"contentId": "PL1", "contentType": "LOCKUP_CONTENT_TYPE_PLAYLIST"}}
    assert list(_search(_Session(_html(_page([_section(playlist)]))))) == []


@pytest.mark.parametrize("read", [list, len, lambda r: [v.video_id for v in r]], ids=["list", "len", "iterate"])
def test_reading_a_failed_result_again_raises_again(load_fixture, read):
    results = _search(_Session(_html(load_fixture(FIXTURE.format("page1"))), _Resp("", 500)))
    for _ in range(2):
        with pytest.raises(OSError):
            read(results)
    assert results[0].video_id == PAGE1_IDS[0]


@pytest.mark.parametrize("handle", ["some.handle", "some-handle", "some_handle", "a.b-c_d"])
def test_a_handle_keeps_its_dots_hyphens_and_underscores(handle):
    for suffix in ("", "/videos", "?si=x"):
        assert Channel(f"https://www.youtube.com/@{handle}{suffix}").channel_url == f"https://www.youtube.com/@{handle}"
