"""A search reads the results that YouTube sends as view models and movies, in their place."""
import pytest
from mediavocab.taxonomy import MediaType

from tutubo.classification import Category
from tutubo.models import (ChannelPreview, PlaylistPreview, RelatedVideoPreview, VideoPreview, YoutubeMixPreview,
                           short_preview)
from tutubo.search import SearchType, YoutubeSearch


def results(page, search_type=SearchType.ALL):
    s = YoutubeSearch("x")
    # the first page only: the fixture answers no continuation
    sections = page["contents"]["twoColumnSearchResultsRenderer"]["primaryContents"]["sectionListRenderer"]
    contents = [c for c in sections["contents"] if "itemSectionRenderer" in c]
    s.fetch_query = lambda continuation=None: {"contents": {"twoColumnSearchResultsRenderer": {
        "primaryContents": {"sectionListRenderer": {"contents": contents}}}}}
    return list(s._parse_pages(search_type=search_type))


def ids(found):
    return [getattr(r, "video_id", None) or r.playlist_id for r in found]


def test_movies_shorts_and_playlists_keep_their_place(load_fixture):
    found = results(load_fixture("search_2001_a_space_odyssey_full_film"))
    assert ids(found[:5]) == ["PLawr1rgf_CvSiNsWPbLOOrMKbcZRHJud7", "V3Fy4jFqNLw", "KquNk0tcIY4",
                              "fRhtPt6Lwz0", "S9rASDte7P4"]
    assert [type(r) for r in found[:3]] == [PlaylistPreview, VideoPreview, VideoPreview]
    assert ids(found[12:15]) == ["PLgGlTguenMtgzALvv06osrFoVn3KQUqK8", "P4PvEvMKN50", "rDPR44BtQ30"]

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
    assert ids(found[-2:]) == ["mw3kSNIxjqo", "TZxdjqty4G0"] and len(found) == 13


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
