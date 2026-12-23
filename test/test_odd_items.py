"""One odd item ends no list, and a first page of skipped results is not "nothing found"."""
import pytest

from tutubo._utils import ListingError
from tutubo.channel import Channel
from tutubo.search import SearchType, YoutubeSearch


def found(vid):
    return {"videoRenderer": {"videoId": vid, "title": {"runs": [{"text": "t"}]}}}


def page(*entries, continuation=None):
    sections = [{"itemSectionRenderer": {"contents": list(entries)}}]
    if continuation is not None:
        sections.append({"continuationItemRenderer": continuation})
    return {"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": {
        "sectionListRenderer": {"contents": sections}}}}}


def search(data, search_type=SearchType.YOUTUBE, **kwargs):
    s = YoutubeSearch("x", **kwargs)
    s.fetch_query = lambda continuation=None: data
    return list(s.iterate_youtube(search_type=search_type))


def ids(results):
    return [r.video_id for r in results]


def shelf(*items):
    return {"shelfRenderer": {"content": {"verticalListRenderer": {"items": list(items)}}}}


def card(text):
    return {"searchRefinementCardRenderer": {"query": {"runs": [{"text": text}]}}}


ODD = {"newRenderer": {}}


@pytest.mark.parametrize("odd", [ODD, {"lockupViewModel": {}}, {}])
def test_an_odd_item_of_a_shelf_is_passed_over(odd):
    assert ids(search(page(shelf(found("a"), odd, found("b"))))) == ["a", "b"]


@pytest.mark.parametrize("odd", [ODD, {}])
def test_an_odd_card_is_passed_over(odd):
    cards = {"horizontalCardListRenderer": {"cards": [card("a"), odd, card("b")]}}
    assert [r.query for r in search(page(cards))] == ["a", "b"]


@pytest.mark.parametrize("entry", [
    {"shelfRenderer": {}}, {"horizontalCardListRenderer": {}}, ODD])
def test_an_odd_entry_of_a_page_is_passed_over(entry):
    assert ids(search(page(found("a"), entry, found("b")))) == ["a", "b"]


@pytest.mark.parametrize("endpoint", [{}, {"continuationEndpoint": {}},
                                      {"continuationEndpoint": {"continuationCommand": {}}}])
def test_a_next_page_without_a_token_ends_the_list_with_a_warning(endpoint, caplog):
    assert ids(search(page(found("a"), found("b"), continuation=endpoint))) == ["a", "b"]
    assert [r.levelname for r in caplog.records] == ["WARNING"]


@pytest.mark.parametrize("odd", [{"gridPlaylistRenderer": {}}, {"lockupViewModel": {}}, ODD])
def test_an_odd_item_of_the_playlists_tab_is_passed_over(odd):
    items = [{"gridPlaylistRenderer": {"playlistId": "PLa"}}, odd, {"lockupViewModel": {"contentId": "PLb"}}]
    data = {"contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {
        "endpoint": {"commandMetadata": {"webCommandMetadata": {"url": "/@x/playlists"}}}, "selected": True,
        "content": {"sectionListRenderer": {"contents": [{"itemSectionRenderer": {"contents": [
            {"gridRenderer": {"items": items}}]}}]}}}}]}}}
    ch = Channel("https://youtube.com/@x", session=object())
    ch._get_data = lambda url: data if url != ch.channel_url else {"metadata": {}}
    assert ch.playlist_urls == ["https://www.youtube.com/playlist?list=PLa",
                                "https://www.youtube.com/playlist?list=PLb"]


def lockup(vid="v"):
    return {"lockupViewModel": {"contentId": vid, "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
                                "metadata": {"lockupMetadataViewModel": {"title": {"content": "t"}}}}}


MOVIE = {"movieRenderer": {"videoId": "m", "title": {"runs": [{"text": "t"}]}}}
SHORTS = {"gridShelfViewModel": {"contents": [{"shortsLockupViewModel": {
    "onTap": {"innertubeCommand": {"reelWatchEndpoint": {"videoId": "s"}}},
    "overlayMetadata": {"primaryText": {"content": "t"}}}}]}}
DID_YOU_MEAN = {"didYouMeanRenderer": {}}


@pytest.mark.parametrize("entries, named, hint", [
    ([lockup()], "lockupViewModel", True), ([MOVIE, SHORTS], "gridShelfViewModel, movieRenderer", True),
    ([DID_YOU_MEAN, ODD], "newRenderer", False)])
def test_a_first_page_of_skipped_results_raises(entries, named, hint):
    with pytest.raises(ListingError, match=named) as err:
        search(page(*entries))
    assert ("extra_layouts=True" in str(err.value)) is hint


def test_the_skipped_results_come_with_the_flag():
    assert ids(search(page(lockup()), extra_layouts=True)) == ["v"]


@pytest.mark.parametrize("entry, hint", [(SHORTS, True), ({"reelShelfRenderer": {}}, False)])
def test_a_first_page_of_shorts_is_empty_with_one_warning(entry, hint, caplog):
    assert search(page(DID_YOU_MEAN, entry)) == []
    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warned) == 1 and ("shorts=True" in warned[0]) is hint


@pytest.mark.parametrize("entries", [
    [{"backgroundPromoRenderer": {}}, lockup()], [{"messageRenderer": {}}], [DID_YOU_MEAN],
    [{"horizontalCardListRenderer": {"cards": []}}], []])
def test_a_page_that_says_there_is_nothing_is_empty(entries):
    assert search(page(*entries)) == []


def test_a_filtered_search_of_skipped_results_is_empty():
    assert search(page(lockup()), search_type=SearchType.VIDEOS) == []


def test_no_saved_page_raises_with_the_defaults(load_fixture):
    names = load_fixture("default_first_ten")
    assert len(names) == 80
    for name in names:
        sections = load_fixture(name[:-5])["contents"]["twoColumnSearchResultsRenderer"]["primaryContents"]
        kept = [s for s in sections["sectionListRenderer"]["contents"] if "itemSectionRenderer" in s]
        assert search({"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": {
            "sectionListRenderer": {"contents": kept}}}}}), name
