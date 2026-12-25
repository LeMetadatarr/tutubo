"""A null where YouTube sends a result is passed over like a result of an unknown kind."""
import pytest

from test_odd_items import card, found, ids, page, search, shelf
from tutubo._utils import ListingError
from tutubo.search import SearchType, YoutubeSearch

KINDS = ["videoRenderer", "shelfRenderer", "radioRenderer", "playlistRenderer", "channelRenderer",
         "horizontalCardListRenderer", "searchPyvRenderer", "lockupViewModel", "movieRenderer",
         "gridShelfViewModel", "officialCardViewModel"]
INSIDE = [{"shelfRenderer": {"content": None}},
          {"shelfRenderer": {"content": {"verticalListRenderer": None}}},
          {"shelfRenderer": {"content": {"verticalListRenderer": {"items": None}}}},
          {"shelfRenderer": {"content": {"horizontalListRenderer": None}}},
          {"shelfRenderer": {"content": {"horizontalListRenderer": {"items": None}}}},
          {"shelfRenderer": {"content": {"horizontalListRenderer": {"items": [None, {"lockupViewModel": None}]}}}},
          {"horizontalCardListRenderer": {"cards": None}},
          {"gridShelfViewModel": {"contents": None}},
          {"gridShelfViewModel": {"contents": [None, {"shortsLockupViewModel": None}]}},
          {"officialCardViewModel": {"contents": None}},
          {"officialCardViewModel": {"contents": [None, {"horizontalShelfViewModel": None}]}}]
NULLS = [None] + [{kind: None} for kind in KINDS] + INSIDE


@pytest.mark.parametrize("options", [{}, {"shorts": True, "extra_layouts": True}], ids=["plain", "all"])
@pytest.mark.parametrize("entry", NULLS, ids=str)
def test_a_null_result_leaves_the_others(entry, options):
    assert ids(search(page(found("a"), entry, found("b")), **options)) == ["a", "b"]


@pytest.mark.parametrize("odd", [None, {"videoRenderer": None}], ids=str)
def test_a_null_item_of_a_shelf_leaves_the_others(odd):
    data = page(shelf(found("a"), odd, found("b")))
    for options in ({}, {"shorts": True, "extra_layouts": True}):
        assert ids(search(data, **options)) == ["a", "b"]


@pytest.mark.parametrize("odd", [None, {"searchRefinementCardRenderer": None}], ids=str)
def test_a_null_card_leaves_the_others(odd):
    cards = {"horizontalCardListRenderer": {"cards": [card("a"), odd, card("b")]}}
    assert [r.query for r in search(page(cards))] == ["a", "b"]


def test_a_null_next_to_a_video_does_not_hide_it():
    assert ids(search(page({"shelfRenderer": None, **found("a")}))) == ["a"]


@pytest.mark.parametrize("entry", [{"videoRenderer": None}, *INSIDE[:3]], ids=str)
def test_a_page_of_nulls_only_is_not_an_empty_search(entry):
    with pytest.raises(ListingError, match=f"gave no result, it holds {next(iter(entry))}"):
        search(page(entry, None))


def test_a_page_with_no_entry_but_null_holds_no_known_result():
    with pytest.raises(ListingError):
        search(page(None))


def test_a_skipped_null_is_named_like_an_unknown_kind(caplog):
    caplog.set_level("DEBUG", logger="tutubo.search")
    search(page(found("a"), {"videoRenderer": None}, {"newRenderer": {}}, shelf(None, {"newRenderer": {}})))
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        ("DEBUG", "skipped a search result: ['videoRenderer']"),
        ("DEBUG", "skipped a search result: ['newRenderer']"),
        ("DEBUG", "skipped a shelf item: []"),
        ("DEBUG", "skipped a shelf item: ['newRenderer']")]


@pytest.mark.parametrize("renderer", [{"continuationEndpoint": None},
                                      {"continuationEndpoint": {"continuationCommand": None}}], ids=str)
def test_a_null_next_page_ends_the_list_with_a_warning(renderer, caplog):
    assert ids(search(page(found("a"), continuation=renderer))) == ["a"]
    assert [r.levelname for r in caplog.records] == ["WARNING"]


def test_a_null_on_a_later_page_leaves_the_search_going():
    s = YoutubeSearch("x")
    token = {"continuationEndpoint": {"continuationCommand": {"token": "2"}}}
    pages = {None: page(found("a"), {"videoRenderer": None}, continuation=token), "2": page(None, found("b"))}
    s.fetch_query = lambda continuation=None: pages[continuation]
    assert ids(s.iterate_youtube(search_type=SearchType.VIDEOS)) == ["a", "b"]
