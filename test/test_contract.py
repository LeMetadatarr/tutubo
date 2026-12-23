"""The client contract, checked with harvestkit.testkit. No request leaves the machine."""
import json
from types import SimpleNamespace

import pytest
import requests
from harvestkit.testkit import CASES, FakeSite, check_failures, check_search_stops

from tutubo import _utils
from tutubo.channel import Channel, Playlist
from tutubo.search import YoutubeSearch

# The classes that the client has today: those of requests and of its parser.
errors = SimpleNamespace(
    Unavailable=(requests.ConnectionError, requests.Timeout, requests.HTTPError,
                 requests.exceptions.ChunkedEncodingError, RuntimeError),
    AccessDenied=(requests.HTTPError, RuntimeError), NotFound=requests.HTTPError,
    UnreadableReply=(_utils._HTMLParseError, getattr(_utils, "ListingError", ()),
                     requests.JSONDecodeError))
LAYOUT = ["other layout", "json list", "json object", "json null"]
FAILURES = [c for c in CASES if c not in [*LAYOUT, "404"]]
MORE = {"continuationItemRenderer": {"continuationEndpoint": {
    "continuationCommand": {"token": "t"}}}}


def item(video):
    return {"richItemRenderer": {"content": {"videoRenderer": {"videoId": video}}}}


def page(data):
    return (f"<script>var ytInitialData = {json.dumps(data)};</script>"
            '<script>ytcfg.set({"INNERTUBE_API_KEY": "k"});</script>')


def tabs(tab):
    return {"contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": tab}]}}}


@pytest.fixture
def site(monkeypatch, tmp_path):
    monkeypatch.setenv("TUTUBO_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("TUTUBO_BACKOFF", "off")
    url = {"commandMetadata": {"webCommandMetadata": {"url": "/@x/videos"}}}
    grid = {"richGridRenderer": {"contents": [item("aaaaaaaaaaa"), MORE]}}
    lockups = {"sectionListRenderer": {"contents": [{"itemSectionRenderer": {"contents": [
        {"lockupViewModel": {"contentId": "aaaaaaaaaaa"}}]}}]}}
    with FakeSite() as fake, fake.everywhere():
        fake.reply("/@x/videos", page(tabs({"endpoint": url, "content": grid})))
        fake.reply("/@x", page({"metadata": {}}))
        fake.reply("/youtubei/v1/browse", {"onResponseReceivedActions": [
            {"appendContinuationItemsAction": {"continuationItems": [item("bbbbbbbbbbb")]}}]})
        fake.reply("/playlist", page(tabs({"content": lockups})))
        yield fake


def videos(site):
    return list(Channel("https://youtube.com/@x", session=site.session()).videos)


def playlist(site):
    return Playlist("https://youtube.com/playlist?list=P", session=site.session()).videos


def search(site):
    return YoutubeSearch("x", session=site.session()).iterate_videos(max_res=1)


def test_the_good_replies_are_read(site):
    assert [v.video_id for v in videos(site)] == ["aaaaaaaaaaa", "bbbbbbbbbbb"]
    assert [v.video_id for v in playlist(site)] == ["aaaaaaaaaaa"]


@pytest.mark.parametrize("call", [videos, playlist, search])
def test_a_failure_raises(site, call):
    check_failures(lambda: call(site), errors, site, cases=FAILURES,
                   skip=("E1", "E4", "Q1"))


def test_a_listing_does_not_stop_at_a_failed_page(site):
    check_search_stops(lambda: videos(site), errors, site, cases=FAILURES,
                       skip=("E1", "E4", "Q1"))


@pytest.mark.parametrize("call", [videos, playlist])
def test_another_layout_raises(site, call):
    check_failures(lambda: call(site), errors, site, cases=LAYOUT, skip=("E1",))


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="#80: another layout ends a list")
def test_a_later_page_of_another_layout_raises(site):
    check_search_stops(lambda: videos(site), errors, site, cases=LAYOUT, skip=("E1",))


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="#80: another layout, no result")
def test_a_search_refuses_another_layout(site):
    check_failures(lambda: search(site), errors, site, cases=LAYOUT, skip=("E1",))


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="#81: no error classes, raw errors")
def test_errors_are_those_of_the_contract(site):
    check_failures(lambda: videos(site), errors, site, skip=("404", "R1", "Q1"))


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="#82: the time limit is fixed at 30 s")
def test_the_caller_sets_the_time_limit(site):
    check_failures(lambda: videos(site), errors, site, cases=["time limit"],
                   skip=("E1", "E4"))
