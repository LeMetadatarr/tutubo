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


@pytest.mark.parametrize("second", [[section(LOCKUP)], [section({"messageRenderer": {}})], []])
def test_a_search_that_gives_nothing_raises_after_two_pages(second):
    s = search([section(LOCKUP)], second, [section(video("c"))])
    with pytest.raises(ListingError):
        ids(s)
    assert s.asked == [None, "1"]


def test_a_video_of_a_lockup_is_not_given_again_as_a_plain_video():
    lockup = {"lockupViewModel": {
        "contentId": "vvvvvvvvvvv", "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
        "metadata": {"lockupMetadataViewModel": {"title": {"content": "A video"}}}}}
    found = ids(search([section(lockup)], [section(video("vvvvvvvvvvv"))], extra_layouts=True))
    assert found == ["vvvvvvvvvvv"]
