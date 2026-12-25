"""A page of another layout raises; an empty page of a known layout stays empty."""
import json

import pytest

from tutubo._utils import ListingError
from tutubo.channel import Channel, Playlist
from tutubo.search import YoutubeSearch

MORE = {"continuationItemRenderer": {"continuationEndpoint": {
    "continuationCommand": {"token": "t"}}}}
MESSAGE = {"sectionListRenderer": {"contents": [{"itemSectionRenderer": {"contents": [
    {"messageRenderer": {}}]}}]}}
NEW = {"richItemRenderer": {"content": {"newViewModel": {}}}}
SHORT = {"richItemRenderer": {"content": {"shortsLockupViewModel": {
    "onTap": {"innertubeCommand": {"reelWatchEndpoint": {"videoId": "sssssssssss"}}},
    "overlayMetadata": {"primaryText": {"content": "A short"},
                        "secondaryText": {"content": "1.2M views"}}}}}}
OTHER_LAYOUTS = [[], {}, {"contents": {}}, {"contents": {"newRenderer": {}}}]


def video(vid):
    return {"richItemRenderer": {"content": {"videoRenderer": {"videoId": vid}}}}


def tabs(name, content, selected=True):
    def tab(part, **extra):
        return {"tabRenderer": {"endpoint": {"commandMetadata": {"webCommandMetadata": {
            "url": f"/@x/{part}"}}}, **extra}}

    listed = tab(name, selected=selected, **({} if content is None else {"content": content}))
    return {"contents": {"twoColumnBrowseResultsRenderer": {"tabs": [tab("featured"), listed]}}}


def grid(*items):
    return {"richGridRenderer": {"contents": list(items)}}


def channel(data, reply=None):
    ch = Channel("https://youtube.com/@x", session=object())
    ch._get_data = lambda url: data if url != ch.channel_url else {"metadata": {}}
    ch._continuation_post = lambda token: json.dumps(reply)
    return ch


def playlist(data, reply=None):
    pl = Playlist("https://youtube.com/playlist?list=P", session=object())
    pl._html = f"<script>var ytInitialData = {json.dumps(data)};</script>"
    pl._continuation_post = lambda token: json.dumps(reply)
    return pl


def playlist_page(*entries):
    content = {"sectionListRenderer": {"contents": [{"itemSectionRenderer": {"contents": list(entries)}}]}}
    return {"contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {"content": content}}]}}}


def search(*replies):
    s = YoutubeSearch("x")
    left = list(replies)
    s.fetch_query = lambda continuation=None: left.pop(0)
    return [v.video_id for v in s.iterate_videos()]


def results(*entries, more=False):
    sections = [{"itemSectionRenderer": {"contents": list(entries)}}]
    return {"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": {
        "sectionListRenderer": {"contents": sections + ([MORE] if more else [])}}}}}


def found(vid):
    return {"videoRenderer": {"videoId": vid, "title": {"runs": [{"text": "t"}]}}}


def ids(listing):
    return [v.video_id for v in listing]


@pytest.mark.parametrize("data", OTHER_LAYOUTS)
@pytest.mark.parametrize("read", [
    lambda d: list(channel(d).videos), lambda d: list(channel(d).shorts),
    lambda d: channel(d).playlist_urls, lambda d: list(channel(d).podcasts),
    lambda d: list(playlist(d).videos), lambda d: search(d),
], ids=["videos", "shorts", "playlists", "podcasts", "playlist", "search"])
def test_another_layout_raises(read, data):
    with pytest.raises(ListingError):
        read(data)


LATER = [{}, {"onResponseReceivedActions": []}, None,
         {"onResponseReceivedActions": [{"appendContinuationItemsAction": {"continuationItems": [NEW]}}]}]


def warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]


@pytest.mark.parametrize("reply", LATER)
def test_an_unknown_later_page_ends_a_list_that_has_items(reply, caplog):
    listing = channel(tabs("videos", grid(video("aaaaaaaaaaa"), MORE)), reply).videos
    assert ids(listing) == ["aaaaaaaaaaa"] and len(warnings(caplog)) == 1
    pl = playlist(playlist_page({"lockupViewModel": {"contentId": "a"}}, MORE), reply)
    pl._initial_data = None
    pl._html = "<script>var ytInitialData = %s;</script>" % json.dumps(
        {"contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {"content": {
            "sectionListRenderer": {"contents": [{"itemSectionRenderer": {"contents": [
                {"lockupViewModel": {"contentId": "a"}}]}}, MORE]}}}}]}}})
    assert ids(pl.videos) == ["a"] and len(warnings(caplog)) == 2


@pytest.mark.parametrize("reply", LATER)
def test_an_unknown_later_page_raises_when_nothing_was_read(reply):
    with pytest.raises(ListingError):
        list(channel(tabs("videos", grid(MORE)), reply).videos)


def test_the_thumbnail_of_a_playlist_that_cannot_be_read_is_none(caplog):
    pl = playlist({"alerts": [{"alertRenderer": {"type": "ERROR"}}]})
    assert pl.thumbnail_url is None and len(warnings(caplog)) == 1


def test_a_channel_search_of_shorts_only_is_read():
    short = SHORT["richItemRenderer"]["content"]
    found, _ = channel({})._search_items([{"itemSectionRenderer": {"contents": [short]}}], [])
    assert ids(found) == ["sssssssssss"]


@pytest.mark.parametrize("name, content", [
    ("videos", grid(NEW)), ("videos", {"newRenderer": {}}),
    ("podcasts", grid(NEW)), ("playlists", {"newRenderer": {}}),
    ("playlists", {"sectionListRenderer": {"contents": [{"itemSectionRenderer": {"contents": [
        {"gridRenderer": {"items": [{"newViewModel": {}}]}}]}}]}}),
])
def test_a_tab_of_unknown_content_raises(name, content):
    ch = channel(tabs(name, content))
    with pytest.raises(ListingError):
        list({"videos": lambda: ch.videos, "podcasts": lambda: ch.podcasts,
              "playlists": lambda: ch.playlist_urls}[name]())


def test_an_unknown_item_is_skipped():
    assert ids(channel(tabs("videos", grid(NEW, video("aaaaaaaaaaa")))).videos) == ["aaaaaaaaaaa"]
    assert ids(playlist(playlist_page({"newViewModel": {}},
                                      {"lockupViewModel": {"contentId": "a"}})).videos) == ["a"]
    assert search(results({"newViewModel": {}}, found("a"))) == ["a"]


@pytest.mark.parametrize("data", [
    tabs("videos", grid()), tabs("videos", MESSAGE), tabs("videos", None, selected=False),
    tabs("releases", grid()),
], ids=["no videos", "a message", "another tab selected", "no such tab"])
def test_a_channel_without_videos_is_empty(data):
    ch = channel(data)
    assert list(ch.videos) == [] and ch.playlist_urls == [] and list(ch.podcasts) == []


def test_an_empty_playlist_and_a_search_without_a_match_are_empty():
    assert list(playlist(playlist_page()).videos) == []
    assert list(playlist(playlist_page({"messageRenderer": {}})).videos) == []
    assert search(results({"messageRenderer": {}})) == []
    assert search(results({"backgroundPromoRenderer": {}})) == []


@pytest.mark.parametrize("reply", [{}, results({"newViewModel": {}}, more=True)])
def test_an_unknown_later_search_page_ends_the_results(reply, caplog):
    assert search(results(found("a"), more=True), reply) == ["a"] and len(warnings(caplog)) == 1
    with pytest.raises(ListingError):
        search(results(more=True), reply)


def test_shorts_are_read_from_the_layout_that_youtube_serves():
    short, = channel(tabs("shorts", grid(SHORT))).shorts
    assert (short.video_id, short.title, short.view_count) == ("sssssssssss", "A short", "1.2M views")


SECTIONS = [{}, {"contents": []}, {"contents": [{"itemSectionRenderer": {}}]},
            {"contents": [{"itemSectionRenderer": {"contents": []}}]}]
EMPTY_TABS = [{"sectionListRenderer": body} for body in SECTIONS] + [
    {"richGridRenderer": {}}, {"richGridRenderer": {"contents": []}}]
EMPTY_PLAYLISTS = EMPTY_TABS[:4] + [
    {"sectionListRenderer": {"contents": [{"itemSectionRenderer": {"contents": [
        {"playlistVideoListRenderer": body}]}}]}} for body in ({}, {"contents": []}, {"continuations": []})]
ALERT = {"alerts": [{"alertRenderer": {"type": "ERROR"}}]}


def playlist_of(content):
    return {"contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {"content": content}}]}}}


def searched(body):
    return {"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": {"sectionListRenderer": body}}}}


LISTINGS = {
    "videos": lambda c, a: list(channel({**tabs("videos", c), **a}).videos),
    "shorts": lambda c, a: list(channel({**tabs("shorts", c), **a}).shorts),
    "playlists": lambda c, a: channel({**tabs("playlists", c), **a}).playlist_urls,
    "podcasts": lambda c, a: list(channel({**tabs("podcasts", c), **a}).podcasts),
    "playlist": lambda c, a: list(playlist({**playlist_of(c), **a}).videos),
    "search": lambda c, a: search({**searched(c["sectionListRenderer"]), **a}),
}
CASES = [(name, content) for name in LISTINGS
         for content in (EMPTY_PLAYLISTS if name == "playlist" else EMPTY_TABS[:4] if name == "search" else EMPTY_TABS)]


@pytest.mark.parametrize("name, content", CASES)
def test_a_known_container_without_entries_is_empty(name, content):
    assert LISTINGS[name](content, {}) == []


@pytest.mark.parametrize("name, content", CASES)
def test_an_empty_page_with_an_error_alert_raises(name, content):
    with pytest.raises(ListingError):
        LISTINGS[name](content, ALERT)


@pytest.mark.parametrize("name", LISTINGS)
def test_an_unknown_renderer_in_a_known_container_raises(name):
    content = {"sectionListRenderer": {"contents": [{"itemSectionRenderer": {"contents": [{"newRenderer": {}}]}}]}}
    with pytest.raises(ListingError):
        LISTINGS[name](content, {})


def test_a_search_without_results_is_told_apart_from_a_new_layout():
    notice = {"backgroundPromoRenderer": {"icon": {"iconType": "EMPTY_SEARCH"}}}
    assert search(results(notice)) == []
    with pytest.raises(ListingError):
        search({"contents": {"aNewLayout": {}}})


NO_ITEMS = {"onResponseReceivedActions": [{"appendContinuationItemsAction": {}}]}


def test_a_later_page_without_the_item_key_is_empty(caplog):
    page = tabs("videos", grid(video("a"), MORE))
    assert ids(channel(page, NO_ITEMS).videos) == ["a"]
    assert ids(playlist(playlist_page({"playlistVideoListRenderer": {"contents": [
        {"playlistVideoRenderer": {"videoId": "b"}}, MORE]}}), NO_ITEMS).videos) == ["b"]
    later = {"onResponseReceivedCommands": NO_ITEMS["onResponseReceivedActions"]}
    assert search(results(found("c"), more=True), later) == ["c"]
    assert warnings(caplog) == []


def test_a_later_page_with_null_items_is_empty():
    reply = {"onResponseReceivedActions": [{"appendContinuationItemsAction": {"continuationItems": None}}]}
    assert ids(channel(tabs("videos", grid(video("a"), MORE)), reply).videos) == ["a"]
    assert ids(playlist(playlist_page({"playlistVideoListRenderer": {"contents": [
        {"playlistVideoRenderer": {"videoId": "b"}}, MORE]}}), reply).videos) == ["b"]
