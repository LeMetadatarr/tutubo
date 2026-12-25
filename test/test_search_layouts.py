"""A search reads the results that YouTube sends as view models and movies, in their place."""
import pytest
from mediavocab.taxonomy import MediaType

from tutubo.classification import Category
from tutubo.models import (ChannelPreview, PlaylistPreview, RelatedVideoPreview, VideoPreview, YoutubeMixPreview,
                           lockup_preview, short_preview)
from tutubo.search import SearchType, YoutubeSearch


def search(page, **kwargs):
    """A search whose only page is ``page``: the fixtures answer no continuation."""
    s = YoutubeSearch("x", **kwargs)
    sections = page["contents"]["twoColumnSearchResultsRenderer"]["primaryContents"]["sectionListRenderer"]
    contents = [c for c in sections["contents"] if "itemSectionRenderer" in c]
    s.fetch_query = lambda continuation=None: {"contents": {"twoColumnSearchResultsRenderer": {
        "primaryContents": {"sectionListRenderer": {"contents": contents}}}}}
    return s


def results(page, search_type=SearchType.ALL, **kwargs):
    s = search(page, **{"shorts": True, "extra_layouts": True, **kwargs})
    return list(s._parse_pages(search_type=search_type))


def ids(found):
    return [getattr(r, "video_id", None) or r.playlist_id for r in found]


def test_movies_shorts_and_playlists_keep_their_place(load_fixture):
    found = results(load_fixture("search_2001_a_space_odyssey_full_film"))
    assert ids(found[:5]) == ["PLawr1rgf_CvSiNsWPbLOOrMKbcZRHJud7", "V3Fy4jFqNLw", "KquNk0tcIY4",
                              "fRhtPt6Lwz0", "S9rASDte7P4"]
    assert [type(r) for r in found[:3]] == [PlaylistPreview, VideoPreview, VideoPreview]
    assert ids(found[11:14]) == ["PLgGlTguenMtgzALvv06osrFoVn3KQUqK8", "P4PvEvMKN50", "rDPR44BtQ30"]

    movie = found[1]
    assert (movie.title, movie.author, movie.length) == ("2001: A Space Odyssey", "YouTube Movies", 8928)
    assert movie.has_captions and movie.description_snippet.startswith("Stanley Kubrick")
    short = found[2]
    assert (short.title, short.author, short.channel_url) == ("2001 a Space Odyssey, Stanley Kubrick", "", "")
    assert (short.short_view_count, short.length, short.is_live) == ("124K views", 0, False)
    assert short.as_dict["url"] == "https://www.youtube.com/watch?v=KquNk0tcIY4"


def test_a_playlist_lockup_reads_like_a_playlist_result(load_fixture):
    found = results(load_fixture("search_1984_george_orwell_audiobook_narrated_by"))
    playlist = found[5]
    assert type(playlist) is PlaylistPreview
    assert playlist.playlist_id == "PLkf6VWKoschJJJhNUF-VwS0fHDsEpmNmc"
    assert playlist.title == "1984 - George Orwell (Completo - Narração Humana)"
    assert playlist.video_count == 10 and playlist.featured_videos == []
    assert playlist.thumbnail_url.startswith("https://i.ytimg.com/vi/GxBjnliRX1U/")
    assert playlist.as_dict["url"] == "https://www.youtube.com/playlist?list=PLkf6VWKoschJJJhNUF-VwS0fHDsEpmNmc"


def test_playlists_of_a_shelf_are_read(load_fixture):
    found = results(load_fixture("search_richard_feynman_lecture_physics"), SearchType.PLAYLISTS)
    assert "PLI3TocC2xS245Oc3BN348AcaECXtbkDbG" in ids(found)
    assert all(type(r) is PlaylistPreview for r in found)


def test_the_videos_and_the_mix_of_a_card_are_read(load_fixture):
    found = results(load_fixture("search_official_card"))
    assert type(found[0]) is YoutubeMixPreview and found[0].title == "Mix - Taylor Swift"
    video = found[1]
    assert type(video) is VideoPreview
    assert video.video_id == "ko70cExuzZM"
    assert video.title == "Taylor Swift - The Fate of Ophelia (Official Music Video)"
    assert (video.author, video.channel_id) == ("Taylor Swift", "UCqECaJ8Gagnn7YCbPEzWH6g")
    assert video.channel_url == "https://www.youtube.com/channel/UCqECaJ8Gagnn7YCbPEzWH6g"
    assert (video.length, video.short_view_count, video.published_time) == (239, "618M views", "1 year ago")
    assert ids(found[-2:]) == ["mw3kSNIxjqo", "TZxdjqty4G0"] and len(found) == 12  # one video is in two shelves


@pytest.mark.parametrize("search_type, kinds", [
    (SearchType.VIDEOS, {VideoPreview}), (SearchType.PLAYLISTS, set()),
    (SearchType.YOUTUBE_MIX, {YoutubeMixPreview}), (SearchType.CHANNELS, set()),
])
def test_a_search_type_gives_only_its_kind(load_fixture, search_type, kinds):
    found = results(load_fixture("search_official_card"), search_type)
    assert {type(r) for r in found} == kinds
    assert not any(isinstance(r, (ChannelPreview, RelatedVideoPreview)) for r in found)


def test_a_short_is_not_a_movie():
    short = short_preview({"onTap": {"innertubeCommand": {"reelWatchEndpoint": {"videoId": "aaaaaaaaaaa"}}},
                           "overlayMetadata": {"primaryText": {"content": "Alien full movie"}}})
    assert short.classification.media_type == MediaType.SHORT_FILM
    assert short.content_type == Category.SHORT_FILM


def key(r):
    return getattr(r, "video_id", None) or getattr(r, "playlist_id", None) or getattr(r, "channel_id", None) or r.query


def test_a_default_search_gives_the_same_first_ten_results(load_fixture):
    # recorded with the parser that reads none of the other layouts
    expected = load_fixture("default_first_ten")
    assert len(expected) == 80
    got = {name: [key(r) for r in search(load_fixture(name[:-5])).iterate_youtube(max_res=10)]
           for name in expected}
    assert got == expected


@pytest.mark.parametrize("kwargs, shorts, movies", [
    ({}, False, False), ({"shorts": True}, True, False), ({"extra_layouts": True}, False, True)])
def test_each_other_layout_comes_only_when_asked(load_fixture, kwargs, shorts, movies):
    found = list(search(load_fixture("search_2001_a_space_odyssey_full_film"), **kwargs).iterate_youtube())
    assert ("KquNk0tcIY4" in [key(r) for r in found]) is shorts
    assert ("V3Fy4jFqNLw" in [key(r) for r in found]) is movies


def test_a_short_is_given_once_and_not_beside_its_video(load_fixture):
    pages = load_fixture("default_first_ten")
    given = 0
    for name in pages:
        found = results(load_fixture(name[:-5]), extra_layouts=False)
        shorts = [r.video_id for r in found if isinstance(r, VideoPreview) and r._raw_data.get("isShort")]
        others = [r.video_id for r in found if isinstance(r, VideoPreview) and not r._raw_data.get("isShort")]
        assert len(shorts) == len(set(shorts)) and not set(shorts) & set(others), name
        given += len(shorts)
    assert given > 100


@pytest.mark.parametrize("content_type, content_id", [
    ("LOCKUP_CONTENT_TYPE_PLAYLIST", "PL1"), ("LOCKUP_CONTENT_TYPE_PODCAST", "PL2"),
    ("LOCKUP_CONTENT_TYPE_PLAYLIST", "RD1")])
def test_a_collection_without_a_thumbnail_is_left_out(content_type, content_id):
    assert lockup_preview({"contentId": content_id, "contentType": content_type,
                           "metadata": {"lockupMetadataViewModel": {"title": {"content": "t"}}}}) is None


@pytest.mark.parametrize("kwargs, layout", [
    ({"extra_layouts": False, "shorts": True}, "movieRenderer"),
    ({"extra_layouts": True, "shorts": False}, "gridShelfViewModel")])
def test_a_layout_that_was_not_asked_for_is_named_in_the_debug_log(load_fixture, caplog, kwargs, layout):
    with caplog.at_level("DEBUG", logger="tutubo.search"):
        results(load_fixture("search_2001_a_space_odyssey_full_film"), **kwargs)
    assert f"skipped a result of another layout: ['{layout}'" in caplog.text


def test_no_video_of_another_layout_is_given_twice(load_fixture):
    found = [key(r) for r in results(load_fixture("search_official_card"))]
    assert found.count("mw3kSNIxjqo") == 1
    for name in load_fixture("default_first_ten"):
        videos = [r for r in results(load_fixture(name[:-5]), shorts=False) if type(r) is VideoPreview]
        plain = [key(r) for r in results(load_fixture(name[:-5]), shorts=False, extra_layouts=False)
                 if type(r) is VideoPreview]
        assert len(videos) - len({key(r) for r in videos}) == len(plain) - len(set(plain)), name
