"""A search reads each section of a page, and raises only when the whole search gave nothing."""
import pytest

from tutubo._utils import ListingError
from tutubo.search import YoutubeSearch

LOCKUP = {"lockupViewModel": {"contentId": "a"}}  # no preview can be made of it


def video(vid):
    return {"videoRenderer": {"videoId": vid}}


def section(*entries):
    return {"itemSectionRenderer": {"contents": list(entries)}}


def token(name):
    return {"continuationItemRenderer": {"continuationEndpoint": {"continuationCommand": {"token": name}}}}


def search(*pages, **kwargs):
    """A search that answers ``pages`` in turn; each but the last names the next."""
    s = YoutubeSearch("x", **kwargs)
    s.asked = []

    def fetch(continuation=None):
        n = len(s.asked)
        s.asked.append(continuation)
        sections = list(pages[n]) + ([token(str(n + 1))] if n + 1 < len(pages) else [])
        if continuation is None:
            return {"contents": {"twoColumnSearchResultsRenderer": {
                "primaryContents": {"sectionListRenderer": {"contents": sections}}}}}
        return {"onResponseReceivedCommands": [{"appendContinuationItemsAction": {"continuationItems": sections}}]}

    s.fetch_query = fetch
    return s


def ids(s):
    return [r.video_id for r in s._iterate_and_parse()]


def test_each_section_of_a_page_is_read():
    assert ids(search([section(video("a")), section({"messageRenderer": {}}), section(video("b"))])) == ["a", "b"]


def test_the_next_page_is_read_when_the_first_gives_nothing():
    assert ids(search([section(LOCKUP)], [section(video("b"))])) == ["b"]


AD = {"searchPyvRenderer": {"ads": [{}]}}
NOTICE = {"messageRenderer": {}}


@pytest.mark.parametrize("empty", [[section(LOCKUP)], [section(AD)], [section({"backgroundPromoRenderer": {}})], []])
def test_each_empty_page_is_followed_by_the_next(empty):
    assert ids(search(empty, empty, [section(video("c"))])) == ["c"]


@pytest.mark.parametrize("pages", [
    ([section(LOCKUP)], [section(AD)], [section(LOCKUP)]),
    ([section(AD)], [section(AD)], [section(LOCKUP)]),
    ([section(LOCKUP)], [section(AD)], [])])
def test_a_search_that_gives_nothing_raises_after_its_last_page(pages):
    s = search(*pages)
    with pytest.raises(ListingError, match="lockupViewModel"):
        ids(s)
    assert s.asked == [None, "1", "2"]


def test_a_notice_of_the_last_section_ends_the_search():
    s = search([section(LOCKUP)], [section(NOTICE)], [section(video("c"))])
    with pytest.raises(ListingError, match="lockupViewModel"):
        ids(s)
    assert s.asked == [None, "1"]


def test_a_search_with_nothing_to_skip_is_empty():
    s = search([section(AD)], [section(AD)], [])
    assert ids(s) == [] and s.asked == [None, "1", "2"]


@pytest.mark.parametrize("pages, asked", [
    (([section(video("a"))], [section(video("b"))]), [None]),
    (([section(AD)], [section(video("a"))], [section(video("b"))]), [None, "1"])])
def test_max_res_reads_no_page_after_the_last_result_it_needs(pages, asked):
    s = search(*pages)
    assert [r.video_id for r in s.iterate_youtube(max_res=1)] == ["a"]
    assert s.asked == asked


def test_a_notice_equal_to_one_of_the_last_section_does_not_end_the_search():
    page = [section({"messageRenderer": {}}), section(video("a")), section({"messageRenderer": {}})]
    assert ids(search(page)) == ["a"]


LOCKUP_VIDEO = {"lockupViewModel": {
    "contentId": "vvvvvvvvvvv", "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
    "metadata": {"lockupMetadataViewModel": {"title": {"content": "A video"}}}}}


@pytest.mark.parametrize("first", [
    video("vvvvvvvvvvv"),
    {"shelfRenderer": {"content": {"verticalListRenderer": {"items": [video("vvvvvvvvvvv")]}}}}])
def test_a_plain_video_is_not_given_again_as_a_lockup(first):
    found = ids(search([section(first)], [section(LOCKUP_VIDEO)], extra_layouts=True))
    assert found == ["vvvvvvvvvvv"]


def test_a_video_of_a_lockup_is_not_given_again_as_a_plain_video():
    found = ids(search([section(LOCKUP_VIDEO)], [section(video("vvvvvvvvvvv"))], extra_layouts=True))
    assert found == ["vvvvvvvvvvv"]
