"""Search facades for YouTube and YouTube Music.

``YoutubeSearch`` wraps the public youtube.com search endpoint and yields
typed previews / full objects.  ``YoutubeMusicSearch`` wraps the YT Music API
(via ``ytmusicapi``) and yields music-domain entities.
"""
from __future__ import annotations

import enum
import logging
from typing import Callable, Iterator, Optional

from tutubo import backoff
from tutubo._innertube import search as _innertube_search
from tutubo._utils import ListingError, limit_of
from tutubo.transport import make_session, resolve_family
from tutubo.channel import Channel, Video, Playlist, _check_alerts
from tutubo.models import (
    VideoPreview, RelatedVideoPreview, ChannelPreview,
    PlaylistPreview, YoutubeMixPreview, RelatedSearch,
    lockup_preview, movie_preview, short_preview,
)
from tutubo.ytmus import (
    MusicTrack, MusicVideo, MusicAlbum, MusicPlaylist, MusicArtist,
    search_yt_music as search_yt_music,  # re-exported via tutubo package
)


logger = logging.getLogger(__name__)

#: results that YouTube sends; not every one is read
_KNOWN_RESULTS = frozenset((
    "videoRenderer", "lockupViewModel", "shelfRenderer", "radioRenderer", "playlistRenderer", "channelRenderer",
    "horizontalCardListRenderer", "didYouMeanRenderer", "backgroundPromoRenderer", "messageRenderer",
    "searchPyvRenderer", "movieRenderer", "gridShelfViewModel", "reelShelfRenderer", "adSlotRenderer",
    "showingResultsForRenderer", "includingResultsForRenderer", "officialCardViewModel"))


def _inner(node: dict, *keys: str) -> dict:
    """The object at the path ``keys``; empty when a part is missing or null."""
    for key in keys:
        node = node.get(key) or {}
    return node


def _other_layouts(entry: dict) -> Iterator:
    """The previews of a result that is a view model or a movie, or holds them."""
    if entry.get("lockupViewModel") is not None:
        yield lockup_preview(entry["lockupViewModel"])
    elif entry.get("movieRenderer") is not None:
        yield movie_preview(entry["movieRenderer"])
    elif entry.get("gridShelfViewModel") is not None:
        for item in entry["gridShelfViewModel"].get("contents") or ():
            yield short_preview(_inner(item or {}, "shortsLockupViewModel"))
    else:
        shelves = [_inner(content or {}, "horizontalShelfViewModel")
                   for content in _inner(entry, "officialCardViewModel").get("contents") or ()]
        shelves.append(_inner(entry, "shelfRenderer", "content", "horizontalListRenderer"))
        for shelf in shelves:
            for item in shelf.get("items") or ():
                if item and item.get("lockupViewModel") is not None:
                    yield lockup_preview(item["lockupViewModel"])


def _full_video_ids(entries: list, extra_layouts: bool = False) -> set:
    """Ids of the videos of a page that come with all their fields."""
    found = [_inner(entry, "videoRenderer") for entry in entries]
    for entry in entries:
        shelf = _inner(entry, "shelfRenderer", "content", "verticalListRenderer")
        found += [_inner(item or {}, "videoRenderer") for item in shelf.get("items") or ()]
    ids = {video.get("videoId") for video in found}
    if extra_layouts:
        for entry in entries:
            ids.update(preview.video_id for preview in _other_layouts(entry)
                       if isinstance(preview, VideoPreview) and not preview._raw_data.get("isShort"))
    return ids


class SearchType(enum.IntEnum):
    """Filter applied while iterating raw search-result sections."""

    YOUTUBE = enum.auto()
    VIDEOS = enum.auto()
    RELATED_VIDEOS = enum.auto()
    CHANNELS = enum.auto()
    PLAYLISTS = enum.auto()
    YOUTUBE_MIX = enum.auto()
    RELATED_QUERIES = enum.auto()
    ALL = enum.auto()


#: results that are no content, and the notices that say there is none
_NOTICES = frozenset(("backgroundPromoRenderer", "messageRenderer"))
_NOT_CONTENT = _NOTICES | {"didYouMeanRenderer", "showingResultsForRenderer", "includingResultsForRenderer",
                           "horizontalCardListRenderer", "searchPyvRenderer", "adSlotRenderer"}
_SHORTS_KEYS = frozenset(("gridShelfViewModel", "reelShelfRenderer"))
_OTHER_LAYOUT_KEYS = frozenset(("lockupViewModel", "movieRenderer", "gridShelfViewModel", "officialCardViewModel"))
_SEARCH_TYPES = {VideoPreview: SearchType.VIDEOS, PlaylistPreview: SearchType.PLAYLISTS,
                 YoutubeMixPreview: SearchType.YOUTUBE_MIX}


class YoutubeSearch:
    """Search YouTube and iterate typed results.

    Typical usage pattern — factory + typed iterator::

        for v in YoutubeSearch.for_movies("blade runner").iterate_movies(max_res=5):
            print(v.title, v.length)

        for v in YoutubeSearch.for_tutorials("python asyncio").iterate_tutorials():
            print(v.title)

    Plain search with post-classification::

        for v in YoutubeSearch("lo-fi beats").iterate_by_content_type(ContentType.MUSIC_AUDIO):
            print(v.title)
    """

    # ------------------------------------------------------------------
    # Factory classmethods — enrich the query for better signal/noise
    # (extra keyword arguments, e.g. ``family=``, go to the constructor)
    # ------------------------------------------------------------------

    _timeout: float = 30  # an object built without the constructor
    shorts = extra_layouts = False

    @classmethod
    def for_movies(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} full movie", **kwargs)

    @classmethod
    def for_short_films(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} short film", **kwargs)

    @classmethod
    def for_trailers(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} official trailer", **kwargs)

    @classmethod
    def for_documentaries(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} documentary", **kwargs)

    @classmethod
    def for_behind_the_scenes(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} behind the scenes", **kwargs)

    @classmethod
    def for_anime(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} anime", **kwargs)

    @classmethod
    def for_tv_episodes(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} full episode", **kwargs)

    @classmethod
    def for_audiobooks(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} full audiobook", **kwargs)

    @classmethod
    def for_audio_dramas(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} audio drama", **kwargs)

    @classmethod
    def for_podcasts(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} podcast", **kwargs)

    @classmethod
    def for_stand_up(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} stand up comedy special", **kwargs)

    @classmethod
    def for_interviews(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} interview", **kwargs)

    @classmethod
    def for_lectures(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} lecture", **kwargs)

    @classmethod
    def for_concerts(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} full concert", **kwargs)

    @classmethod
    def for_news(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} news", **kwargs)

    @classmethod
    def for_live_news(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} live news", **kwargs)

    @classmethod
    def for_sport(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} full match", **kwargs)

    @classmethod
    def for_gaming(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} gameplay", **kwargs)

    @classmethod
    def for_tutorials(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} tutorial", **kwargs)

    @classmethod
    def for_reactions(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} reaction", **kwargs)

    @classmethod
    def for_compilations(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} compilation", **kwargs)

    @classmethod
    def for_kids(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} for kids", **kwargs)

    @classmethod
    def for_music_videos(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} official music video", **kwargs)

    @classmethod
    def for_music_audio(cls, query: str, **kwargs) -> "YoutubeSearch":
        return cls(f"{query} official audio", **kwargs)

    # keep old name as alias
    for_music = for_music_videos

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    def __init__(self, query: str, preview: bool = True, thumbnail_url: str = "",
                 session: Optional[object] = None,
                 family: Optional[str] = None, timeout: float = 30,
                 shorts: bool = False, extra_layouts: bool = False) -> None:
        """``shorts`` also gives Shorts. ``extra_layouts`` also gives the movies,
        lockups and cards. Both add results in front of others, so ``max_res``
        then counts them. ``session`` or ``family`` ("ipv4" / "ipv6") route the search and the
        objects its results upgrade to through that session; with neither (and
        no module default family) searches use stdlib ``urllib``."""
        if session is None and resolve_family(family) is not None:
            session = make_session(family)
        self._session = session
        self._timeout = timeout
        self.shorts, self.extra_layouts = shorts, extra_layouts
        self.query: str = query
        self.preview: bool = preview
        self.thumbnail_url: str = thumbnail_url
        self._initial_results: Optional[dict] = None

    def fetch_query(self, continuation: Optional[str] = None) -> dict:
        """Run the search (or fetch the next page) and return the raw response."""
        kwargs = {}
        if self._session is not None:
            kwargs["session"] = self._session
        if self._timeout != 30:
            kwargs["timeout"] = self._timeout
        result = _innertube_search(self.query, continuation, **kwargs)
        if not self._initial_results:
            self._initial_results = result
        return result

    @property
    def as_dict(self) -> dict:
        return {'query': self.query, 'image': self.thumbnail_url}

    # ------------------------------------------------------------------
    # Low-level iteration
    # ------------------------------------------------------------------

    def iterate_youtube(self, max_res: int = -1, search_type: SearchType = SearchType.YOUTUBE) -> Iterator:
        """Yield up to ``max_res`` raw results matching ``search_type``.

        When ``preview`` is False each item is upgraded to a full object via
        :meth:`get`, which costs an extra HTTP request per item.
        """
        for idx, r in enumerate(self._iterate_and_parse(search_type=search_type), 1):
            if not self.preview:
                r = r.get()
            yield r
            if idx == max_res:  # before the next page is asked for
                break

    def _iterate_and_parse(self, continuation: Optional[str] = None,
                           search_type: SearchType = SearchType.ALL) -> Iterator:
        read = False
        try:
            for r in self._parse_pages(continuation, search_type):
                r._session, r._timeout = self._session, self._timeout
                read = True
                yield r
        except ListingError as exc:  # a later page: keep what came
            if not read:
                raise
            logger.warning("search %r ends early: %s", self.query, exc)

    def _check_skipped(self, skipped: list) -> None:
        """For an unfiltered search that gave no result: raise ``ListingError``
        when ``skipped``, its results that were not read, holds one."""
        if not skipped:
            return
        kinds = sorted({next(iter(entry)) for entry in skipped})
        if _SHORTS_KEYS.issuperset(kinds) and not (self.shorts and "gridShelfViewModel" in kinds):
            hint = "; pass shorts=True to read them" if "gridShelfViewModel" in kinds else ""
            logger.warning("search %r: no result, only Shorts%s", self.query, hint)
            return
        hint = ""
        if not self.extra_layouts and any(
                preview is not None for entry in skipped if "gridShelfViewModel" not in entry
                for preview in _other_layouts(entry)):
            hint = "; pass extra_layouts=True to read them"
        raise ListingError(f"the search of {self.query!r} gave no result, it holds {', '.join(kinds)}{hint}")

    def _parse_pages(self, continuation: Optional[str] = None,
                     search_type: SearchType = SearchType.ALL,
                     given: Optional[set] = None, missed: Optional[list] = None,
                     listed: Optional[set] = None) -> Iterator:
        """``given`` and ``listed`` hold the ids of the videos of other layouts and
        of the plain videos that an earlier page or this one gave. ``missed`` holds
        the results that were not read, while the search has given nothing."""
        if given is None:  # the first call
            given, listed = set(), set()
            if continuation is None and search_type in (SearchType.ALL, SearchType.YOUTUBE):
                missed = []
        raw_results = self.fetch_query(continuation)

        try:
            if 'contents' in raw_results:
                sections = (
                    raw_results['contents']['twoColumnSearchResultsRenderer']
                    ['primaryContents']['sectionListRenderer'].get('contents', [])
                )
            else:
                sections = raw_results['onResponseReceivedCommands'][0][
                    'appendContinuationItemsAction'].get('continuationItems', [])
            item_sections = [s['itemSectionRenderer'].get('contents', [])
                             for s in sections if 'itemSectionRenderer' in s]
            entries = [entry for contents in item_sections for entry in contents]
            if entries:
                entries = [entry for entry in entries if entry is not None]
                known = any(_KNOWN_RESULTS & entry.keys() for entry in entries)
            else:
                known = not sections or any(
                    'itemSectionRenderer' in s or 'continuationItemRenderer' in s for s in sections)
                _check_alerts(raw_results)
        except (AttributeError, KeyError, IndexError, TypeError) as exc:
            raise ListingError(f"a search reply of {self.query!r} holds no result list") from exc
        if not known:
            raise ListingError(f"a search page of {self.query!r} holds no known result")

        continuation_renderer = None
        for s in sections:
            if 'continuationItemRenderer' in s:
                continuation_renderer = s['continuationItemRenderer']

        next_continuation = None
        if continuation_renderer is not None:
            next_continuation = _inner(continuation_renderer, 'continuationEndpoint', 'continuationCommand').get('token')

        hits = 0
        ended = False
        if item_sections:
            full = _full_video_ids(entries, self.extra_layouts) if self.shorts else set()
            plain = _full_video_ids(entries) if self.extra_layouts else set()
            for entry in entries:
                video_details = {kind: value for kind, value in entry.items() if value is not None}
                is_shorts = "gridShelfViewModel" in video_details
                wanted = self.shorts if is_shorts else self.extra_layouts
                for preview in _other_layouts(video_details) if wanted else ():
                    if isinstance(preview, VideoPreview):
                        if preview.video_id in (full if is_shorts else plain) or preview.video_id in given or preview.video_id in listed:
                            continue
                        given.add(preview.video_id)
                    if preview is None:
                        logger.debug("skipped a result of another layout: %s", list(entry))
                    elif search_type in (SearchType.ALL, SearchType.YOUTUBE, _SEARCH_TYPES[type(preview)]):
                        hits += 1
                        yield preview

                if video_details.get('searchPyvRenderer', {}).get('ads'):
                    continue

                elif _OTHER_LAYOUT_KEYS & video_details.keys():
                    if not wanted:
                        logger.debug("skipped a result of another layout: %s", list(entry))
                    continue

                elif 'shelfRenderer' in video_details and \
                        search_type in (SearchType.ALL, SearchType.YOUTUBE, SearchType.RELATED_VIDEOS):
                    content = _inner(video_details, 'shelfRenderer', 'content', 'verticalListRenderer')
                    for v in content.get('items') or ():
                        if v and v.get('videoRenderer') is not None:
                            hits += 1
                            listed.add(v['videoRenderer'].get('videoId'))
                            yield RelatedVideoPreview(v['videoRenderer'])
                        else:
                            logger.debug("skipped a shelf item: %s", list(v or ()))
                    continue

                elif 'radioRenderer' in video_details and \
                        search_type in (SearchType.ALL, SearchType.YOUTUBE, SearchType.YOUTUBE_MIX):
                    hits += 1
                    yield YoutubeMixPreview(video_details['radioRenderer'])
                    continue

                elif 'playlistRenderer' in video_details and \
                        search_type in (SearchType.ALL, SearchType.YOUTUBE, SearchType.PLAYLISTS):
                    hits += 1
                    yield PlaylistPreview(video_details['playlistRenderer'])
                    continue

                elif 'channelRenderer' in video_details and \
                        search_type in (SearchType.ALL, SearchType.YOUTUBE, SearchType.CHANNELS):
                    hits += 1
                    yield ChannelPreview(video_details['channelRenderer'])
                    continue

                elif 'horizontalCardListRenderer' in video_details and \
                        search_type in (SearchType.RELATED_QUERIES, SearchType.YOUTUBE, SearchType.ALL):
                    for v in video_details['horizontalCardListRenderer'].get('cards') or ():
                        if v and v.get('searchRefinementCardRenderer') is not None:
                            hits += 1
                            yield RelatedSearch(v['searchRefinementCardRenderer'])
                        else:
                            logger.debug("skipped a card: %s", list(v or ()))
                    continue

                elif 'didYouMeanRenderer' in video_details:
                    continue

                elif 'backgroundPromoRenderer' in video_details:
                    continue

                elif 'messageRenderer' in entry:  # its name says it all, so a null counts
                    if any(entry is e for e in item_sections[-1]):  # the results end here
                        ended = True
                        break
                    continue

                elif 'videoRenderer' in video_details and \
                        video_details['videoRenderer'].get('videoId') not in given and \
                        search_type in (SearchType.ALL, SearchType.YOUTUBE, SearchType.VIDEOS):
                    hits += 1
                    listed.add(video_details['videoRenderer'].get('videoId'))
                    yield VideoPreview(video_details['videoRenderer'])

                else:
                    logger.debug("skipped a search result: %s", list(entry))

        if ended:
            continuation_renderer = next_continuation = None
        if continuation_renderer is not None and not next_continuation:
            raise ListingError(f"a search page of {self.query!r} names a next page without a token")
        if missed is not None:
            # a notice excuses the first page only: a later one does not excuse what was skipped before it
            if hits or (continuation is None and any(_NOTICES & e.keys() for e in entries)):
                missed = None
            else:
                missed += [e for e in entries if e and not _NOT_CONTENT & e.keys()]
        if next_continuation:
            yield from self._parse_pages(next_continuation, search_type, given, missed, listed)
        elif missed is not None:
            self._check_skipped(missed)

    # ------------------------------------------------------------------
    # Typed result iterators
    # ------------------------------------------------------------------

    def iterate_videos(self, max_res: int = -1) -> Iterator:
        """Yield ``VideoPreview`` (or ``Video`` if ``preview=False``) results."""
        for v in self.iterate_youtube(max_res):
            if isinstance(v, (Video, VideoPreview)):
                yield v

    def iterate_related_videos(self, max_res: int = -1) -> Iterator:
        """Yield videos surfaced inside related-video shelves."""
        for v in self.iterate_youtube(max_res):
            if isinstance(v, RelatedVideoPreview):
                yield v

    def iterate_channels(self, max_res: int = -1) -> Iterator:
        """Yield channel results."""
        for v in self.iterate_youtube(max_res):
            if isinstance(v, (Channel, ChannelPreview)):
                yield v

    def iterate_playlists(self, max_res: int = -1) -> Iterator:
        """Yield playlist results."""
        for v in self.iterate_youtube(max_res):
            if isinstance(v, (PlaylistPreview, Playlist)):
                yield v

    def iterate_mixes(self, max_res: int = -1) -> Iterator:
        """Yield YouTube Mix (radio) results."""
        for v in self.iterate_youtube(max_res):
            if isinstance(v, YoutubeMixPreview):
                yield v

    def iterate_queries(self, max_res: int = -1) -> Iterator:
        """Yield related search-query suggestions."""
        for v in self.iterate_youtube(max_res):
            if isinstance(v, RelatedSearch):
                yield v

    # ------------------------------------------------------------------
    # Content-type filtered iterators
    # ------------------------------------------------------------------

    def iterate_by_content_type(self, content_type: "object", max_res: int = -1) -> Iterator:
        """Yield VideoPreview objects whose classified content_type matches."""
        n = 0
        for v in self.iterate_videos():
            if v.content_type == content_type:
                yield v
                n += 1
                if 0 < max_res <= n:
                    break

    def _iter_ct(self, ct_name: str, max_res: int) -> Iterator:
        from tutubo.classification import Category
        return self.iterate_by_content_type(Category[ct_name], max_res=max_res)

    def iterate_movies(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("MOVIE", max_res)

    def iterate_short_films(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("SHORT_FILM", max_res)

    def iterate_trailers(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("TRAILER", max_res)

    def iterate_documentaries(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("DOCUMENTARY", max_res)

    def iterate_behind_the_scenes(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("BEHIND_THE_SCENES", max_res)

    def iterate_anime(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("ANIME", max_res)

    def iterate_tv_episodes(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("TV_EPISODE", max_res)

    def iterate_audiobooks(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("AUDIOBOOK", max_res)

    def iterate_audio_dramas(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("AUDIOBOOK", max_res)

    def iterate_podcasts(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("PODCAST", max_res)

    def iterate_stand_up(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("STAND_UP", max_res)

    def iterate_interviews(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("INTERVIEW", max_res)

    def iterate_lectures(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("LECTURE", max_res)

    def iterate_concerts(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("CONCERT", max_res)

    def iterate_news(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("NEWS", max_res)

    def iterate_live_news(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("LIVE_NEWS", max_res)

    def iterate_live_radio(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("LIVE_RADIO", max_res)

    def iterate_iptv(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("IPTV", max_res)

    def iterate_sport(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("SPORT", max_res)

    def iterate_gaming(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("GAMING", max_res)

    def iterate_tutorials(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("TUTORIAL", max_res)

    def iterate_reactions(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("REACTION", max_res)

    def iterate_compilations(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("COMPILATION", max_res)

    def iterate_kids(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("KIDS", max_res)

    def iterate_music_videos(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("MUSIC_VIDEO", max_res)

    def iterate_music_audio(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("MUSIC_AUDIO", max_res)

    def iterate_social_clips(self, max_res: int = -1) -> Iterator:
        return self._iter_ct("SOCIAL_CLIP", max_res)

def _enrich(result: dict, call: Callable) -> None:
    """Merge the detail ``call`` makes for ``result`` into it. A call that fails leaves ``result`` as it was; a bot check stops the search."""
    try:
        result.update(backoff.guarded("search", call, result["browseId"]))
    except backoff.BackedOff:
        raise
    except Exception:
        pass


class YoutubeMusicSearch:
    """Search the YouTube Music catalogue (music.youtube.com).

    Returns structured music entities — ``MusicTrack``, ``MusicAlbum``,
    ``MusicArtist``, ``MusicPlaylist``, ``MusicVideo`` — sourced from the
    YouTube Music API via ``ytmusicapi``.

    This is a **completely separate surface** from ``YoutubeSearch``:

    * ``YoutubeSearch`` — searches youtube.com; yields ``VideoPreview``,
      ``ChannelPreview``, ``PlaylistPreview`` etc.  Results are classified by
      ``ContentType`` and tagged by ``extract_tags``.
    * ``YoutubeMusicSearch`` — searches music.youtube.com; yields music-domain
      objects (``MusicTrack``, ``MusicAlbum``, ``MusicArtist`` …) with
      structured metadata (ISRC, album art, artist browse IDs).  ``ContentType``
      does not apply to these results.

    Typical usage::

        from tutubo import YoutubeMusicSearch

        for track in YoutubeMusicSearch("Black Sabbath").iterate_tracks(max_res=5):
            print(track.title, track.artist, track.duration)

        for album in YoutubeMusicSearch("Paranoid").iterate_albums(max_res=3):
            print(album.title, album.year)
    """

    def __init__(self, query: str, session: Optional[object] = None,
                 family: Optional[str] = None) -> None:
        """``session`` or ``family`` ("ipv4" / "ipv6") give this search its own
        ``YTMusic`` client on that session instead of the shared singleton."""
        if session is None and resolve_family(family) is not None:
            from tutubo.ytmus import pinned_session
            session = pinned_session(family)
        self.query: str = query
        self._session = session
        self._client = None

    def _ytmusic(self):
        """Return the ``YTMusic`` client, or ``None`` if it failed to init."""
        from tutubo.ytmus import _get_ytmus
        if self._session is None:
            return _get_ytmus()
        if self._client is None:
            self._client = _get_ytmus(session=self._session)
        return self._client

    def _raw_search(self, filter_type: Optional[str] = None) -> list:
        """Call ``YTMusic.search`` with the given filter, returning [] on failure."""
        ym = self._ytmusic()
        if ym is None:
            return []
        kwargs = {"filter": filter_type} if filter_type else {}
        return backoff.guarded("search", ym.search, self.query, **kwargs)

    # ------------------------------------------------------------------
    # Typed iterators — each hits the API with the appropriate filter
    # ------------------------------------------------------------------

    def iterate_tracks(self, max_res: int = -1) -> Iterator:
        """Yield song results as ``MusicTrack`` (type=song) or ``MusicVideo`` (type=video)."""
        n = 0
        for r in self._raw_search("songs"):
            rt = r.get("resultType")
            if rt == "song":
                yield MusicTrack(r)
            elif rt == "video":
                yield MusicVideo(r)
            else:
                continue
            n += 1
            if 0 < max_res <= n:
                break

    def iterate_videos(self, max_res: int = -1) -> Iterator:
        """Yield ``MusicVideo`` results (music videos on the Music catalogue)."""
        n = 0
        for r in self._raw_search("videos"):
            if r.get("resultType") != "video":
                continue
            yield MusicVideo(r)
            n += 1
            if 0 < max_res <= n:
                break

    def iterate_albums(self, max_res: int = -1) -> Iterator:
        """Yield ``MusicAlbum`` results, enriched with full track listing."""
        ym = self._ytmusic()
        n = 0
        for r in self._raw_search("albums"):
            if r.get("resultType") != "album":
                continue
            _enrich(r, ym.get_album)
            yield MusicAlbum(r)
            n += 1
            if 0 < max_res <= n:
                break

    def iterate_artists(self, max_res: int = -1) -> Iterator:
        """Yield ``MusicArtist`` results, enriched with top tracks and albums."""
        ym = self._ytmusic()
        n = 0
        for r in self._raw_search("artists"):
            if r.get("resultType") != "artist":
                continue
            _enrich(r, ym.get_artist)
            yield MusicArtist(r)
            n += 1
            if 0 < max_res <= n:
                break

    def iterate_playlists(self, max_res: int = -1) -> Iterator:
        """Yield ``MusicPlaylist`` results (community playlists on YT Music)."""
        ym = self._ytmusic()
        n = 0
        for r in self._raw_search("playlists"):
            if r.get("resultType") != "playlist":
                continue
            _enrich(r, ym.get_playlist)
            yield MusicPlaylist(r)
            n += 1
            if 0 < max_res <= n:
                break

    def iterate_all(self, max_res: int = -1) -> Iterator:
        """Yield all result types in API order (mixed tracks, albums, artists, playlists)."""
        ym = self._ytmusic()
        n = 0
        for r in self._raw_search():
            rt = r.get("resultType")
            if rt in ("song", "video"):
                obj = MusicTrack(r) if rt == "song" else MusicVideo(r)
            elif rt == "album":
                _enrich(r, ym.get_album)
                obj = MusicAlbum(r)
            elif rt == "playlist":
                _enrich(r, ym.get_playlist)
                obj = MusicPlaylist(r)
            elif rt == "artist":
                _enrich(r, ym.get_artist)
                obj = MusicArtist(r)
            else:
                continue
            yield obj
            n += 1
            if 0 < max_res <= n:
                break


def search_yt(query: str, as_dict: bool = True, parse: bool = False, max_res: int = 50,
              session: Optional[object] = None, family: Optional[str] = None, timeout: float = 30,
              shorts: bool = False, extra_layouts: bool = False) -> Iterator:
    """Convenience generator: yield ``max_res`` search results for ``query``.

    With ``as_dict=True`` items come out as plain dicts (``.as_dict``).
    With ``parse=True`` previews are upgraded to full objects (extra HTTP per item).
    """
    s = YoutubeSearch(query, preview=not parse, session=session, family=family, **limit_of(timeout))
    s.shorts, s.extra_layouts = shorts, extra_layouts
    for v in s.iterate_youtube(max_res=max_res):
        if as_dict:
            yield v.as_dict
        else:
            yield v
