"""Standalone YouTube Channel/Playlist/Video classes — no pytube dependency.

Fetches and parses youtube.com pages directly via the public ``ytInitialData``
JSON blob and the innertube ``/browse`` continuation endpoint.  All page
requests share a consent cookie (``SOCS``) so EU/GDPR redirects don't kick in.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Iterable, List, Optional, Tuple
from urllib.parse import quote_plus

from tutubo._utils import (limit_of, channel_name, initial_data, get_ytcfg, page_info, DeferredGeneratorList,
                          duration_from_item, title_from_item, ListingError)
from tutubo import backoff
from tutubo.errors import HTTP_ERRORS, CALLER_ERRORS, REQUEST_ERRORS, Unavailable, also, carried, json_of, refused, status_of
from tutubo.transport import default_session, make_session

logger = logging.getLogger(__name__)


def _continuation_token(item: dict) -> Optional[str]:
    """Return the browse continuation token held by *item*, or ``None``.

    YouTube serves the token either as a ``continuationItemRenderer`` or, in the
    newer view-model layout, as a ``continuationItemViewModel``.
    """
    renderer = item.get("continuationItemRenderer")
    if renderer:
        return (renderer.get("continuationEndpoint", {})
                        .get("continuationCommand", {})
                        .get("token"))
    view_model = item.get("continuationItemViewModel")
    if view_model:
        return (view_model.get("continuationCommand", {})
                          .get("innertubeCommand", {})
                          .get("continuationCommand", {})
                          .get("token"))
    return None

#: parts of a list that hold no video but belong to a known page
_KNOWN_ITEMS = frozenset(("richSectionRenderer", "adSlotRenderer", "messageRenderer", "backgroundPromoRenderer",
                          "continuationItemRenderer", "continuationItemViewModel"))
#: how a known page says that it holds nothing
_MESSAGES = frozenset(("messageRenderer", "backgroundPromoRenderer"))


def _kinds(sections: list) -> set:
    """The renderer names of ``sections`` and of their entries."""
    kinds = set()
    for section in sections:
        kinds.update(section)
        for entry in section.get("itemSectionRenderer", {}).get("contents", []):
            kinds.update(entry)
    return kinds


#: renderers that hold a list; YouTube leaves their ``contents`` out when it is empty
_CONTAINERS = frozenset(("sectionListRenderer", "itemSectionRenderer", "playlistVideoListRenderer",
                         "richGridRenderer"))


def _holds_nothing(part: dict) -> bool:
    """Whether ``part`` is a known container without an entry."""
    return bool(part) and all(
        name in _CONTAINERS and isinstance(body, dict) and all(map(_holds_nothing, body.get("contents", [])))
        for name, body in part.items())


def _check_alerts(data: dict) -> None:
    """``ListingError`` for an empty page that carries an error."""
    alerts = data.get("alerts", [])
    if any(alert.get("alertRenderer", {}).get("type") == "ERROR" for alert in alerts):
        raise ListingError(f"an empty page with an error: {alerts}"[:300])


def _tab_name(tab: dict) -> str:
    url = tab.get("endpoint", {}).get("commandMetadata", {}).get("webCommandMetadata", {}).get("url", "")
    return url.split("?")[0].rsplit("/", 1)[-1]


def _browse_tabs(data: dict) -> List[dict]:
    """The tabs of a channel page; ``ListingError`` for a page without them."""
    try:
        tabs = [tab.get("tabRenderer", {})
                for tab in data["contents"]["twoColumnBrowseResultsRenderer"]["tabs"]]
        if tabs:
            return tabs
    except (AttributeError, KeyError, TypeError):
        pass
    alerts = data.get("alerts") if isinstance(data, dict) else None
    raise ListingError(f"a page without channel tabs{f': {alerts}' if alerts else ''}"[:300])


def _continuation_items(data: dict) -> list:
    try:
        action = data["onResponseReceivedActions"][0]["appendContinuationItemsAction"]
        return action.get("continuationItems") or []
    except (AttributeError, KeyError, IndexError, TypeError) as exc:
        raise ListingError("a continuation reply holds no items") from exc


_BROWSE_URL = "https://www.youtube.com/youtubei/v1/browse"


def _request(what: str, send, *, item: bool = False):
    """The reply of the listing request that ``send`` makes."""
    backoff.check("listing")
    try:
        resp = send()
    except CALLER_ERRORS:
        raise
    except REQUEST_ERRORS + (RuntimeError,) as exc:  # RuntimeError: a challenge that the transport cannot pass
        status = status_of(exc)
        if status:  # a raise_for_status hook of the session
            reply = exc.response
            raise refused(what, status, getattr(reply, "headers", None), getattr(reply, "text", ""),
                          type(exc), item=item, response=reply, original=exc) from exc
        raise carried(Unavailable, exc, f"{what}: {exc}") from exc
    try:
        backoff.after("listing", resp)
    except HTTP_ERRORS as exc:
        raise refused(what, getattr(resp, "status_code", None), getattr(resp, "headers", None),
                      getattr(resp, "text", ""), type(exc), item=item, response=resp, original=exc) from exc
    return resp
#: what a page of channel search results can hold; a message says "no match"
_SEARCH_ENTRIES = frozenset(("videoRenderer", "reelItemRenderer", "shortsLockupViewModel", "lockupViewModel",
                             "playlistRenderer", "messageRenderer"))
_BROWSE_CONTEXT = {
    "client": {"clientName": "WEB", "clientVersion": "2.20200720.00.02"}
}


def _browse_context(language: str) -> dict:
    """``_BROWSE_CONTEXT`` with ``hl``/``gl`` taken from an Accept-Language value.

    ``hl`` is set only for a 2-3 letter primary subtag and ``gl`` only for a
    two-letter region subtag; script (``Hant``) and numeric (``419``) subtags
    and wildcards are skipped.
    """
    tag = language.split(",")[0].split(";")[0].strip().replace("_", "-")
    parts = tag.split("-")
    client = dict(_BROWSE_CONTEXT["client"])
    if re.fullmatch(r"[A-Za-z]{2,3}", parts[0]):
        client["hl"] = parts[0].lower()
    region = next((p for p in parts[1:] if re.fullmatch(r"[A-Za-z]{2}", p)), None)
    if region:
        client["gl"] = region.upper()
    return {"client": client}


# Standard headers and consent cookie for all YouTube page requests.
# SOCS is a proto-encoded persistent consent acceptance token required in EU/similar regions.
_YT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
}
_YT_COOKIES = {
    "CONSENT": "YES+cb",
    "SOCS": "CAESEwgDEgk0ODE3Nzk3MjQaAmVuIAEaBgiA_LyaBg",
}


def _new_session(family: Optional[str]) -> object:
    return default_session() if family is None else make_session(family)


class Video:
    """Lightweight YouTube video object populated from channel-page data."""

    def __init__(self, video_id: str, title: Optional[str] = None,
                 thumbnail_url: Optional[str] = None, is_live: bool = False,
                 keywords: Optional[List[str]] = None, view_count: str = "",
                 published_time: str = "", channel_tags: Optional[List[str]] = None,
                 description: str = "",
                 duration_seconds: Optional[int] = None) -> None:
        self.video_id: str = video_id
        self.watch_url: str = f"https://www.youtube.com/watch?v={video_id}"
        self._title: Optional[str] = title
        self._thumbnail_url: Optional[str] = thumbnail_url
        self._is_live: bool = is_live
        self.keywords: List[str] = keywords or []
        self.view_count: str = view_count        # e.g. "31K views"
        self.published_time: str = published_time  # e.g. "5 hours ago"
        self.channel_tags: List[str] = channel_tags or []
        self.description: str = description
        self.duration_seconds: Optional[int] = duration_seconds  # None for live/upcoming

    @property
    def title(self) -> Optional[str]:
        return self._title

    @property
    def thumbnail_url(self) -> str:
        if self._thumbnail_url:
            return self._thumbnail_url
        return f"https://img.youtube.com/vi/{self.video_id}/maxresdefault.jpg"

    @property
    def is_live(self) -> bool:
        return self._is_live

    @property
    def classification(self):
        """Full mediavocab ``ClassificationResult`` inferred from title,
        description and channel tags."""
        from mediavocab.text import classify_video
        return classify_video(
            title=self._title or "",
            description=self.description,
            is_live=self._is_live,
            channel_tags=self.channel_tags,
        )

    @property
    def content_type(self) -> "object":
        """Single tutubo search facet (:class:`~tutubo.classification.Category`),
        collapsed from :attr:`classification`."""
        from tutubo.classification import classify_category
        return classify_category(
            self.classification,
            is_live=self._is_live,
            title=self._title or "",
            tags=self.channel_tags,
        )

    @property
    def tags(self) -> List[str]:
        """Freeform labels from title and description (genre, era, format sub-type, etc.)."""
        from mediavocab.text import extract_tags
        return extract_tags(self._title or "", self.description)

    @property
    def as_dict(self) -> dict:
        return {
            "videoId": self.video_id,
            "url": self.watch_url,
            "title": self.title,
            "image": self.thumbnail_url,
            "is_live": self.is_live,
            "views": self.view_count,
            "published": self.published_time,
            "description": self.description,
            "duration_seconds": self.duration_seconds,
            "content_type": self.content_type,
            "tags": self.tags,
        }

    def caption_tracks(self, session: Optional[object] = None,
                       family: Optional[str] = None) -> List["CaptionTrack"]:
        """Caption tracks of this video, translations included (one watch-page request)."""
        from tutubo.captions import list_caption_tracks
        return list_caption_tracks(self.video_id, session=session, family=family)

    def __repr__(self) -> str:
        return f"<Video {self.video_id!r} title={self.title!r}>"


class Playlist:
    """A YouTube playlist — fetches video URLs from the playlist page."""

    _timeout: float = 30  # an object built without the constructor

    def __init__(self, url: str, session: Optional[object] = None,
                 family: Optional[str] = None,
                 timeout: float = 30) -> None:
        from urllib.parse import urlparse, parse_qs
        parsed = urlparse(url)
        ids = parse_qs(parsed.query).get("list", [])
        if not ids:
            raise ValueError(f"No playlist ID found in URL: {url}")
        self._playlist_id = ids[0]
        self._html: Optional[str] = None
        self._page_info = None
        self._initial_data: Optional[dict] = None
        self._ytcfg: Optional[dict] = None
        self._title: Optional[str] = None
        self._thumbnail_url: Optional[str] = None
        self._session = session if session is not None else _new_session(family)
        self._timeout = timeout

    @property
    def playlist_id(self) -> str:
        return self._playlist_id

    @property
    def playlist_url(self) -> str:
        return f"https://www.youtube.com/playlist?list={self._playlist_id}"

    @property
    def html(self) -> str:
        """Cached HTML of the playlist page (fetched on first access)."""
        if not self._html:
            resp = _request(f"playlist page {self.playlist_url}", lambda: self._session.get(
                self.playlist_url,
                headers={**_YT_HEADERS, "Accept-Language": "en-US,en;q=0.9"},
                cookies=_YT_COOKIES,
                timeout=self._timeout,
            ), item=True)
            self._page_info, self._html = page_info(resp, self.playlist_url), resp.text
        return self._html

    @property
    def data(self) -> dict:
        """Parsed ``ytInitialData`` blob from the playlist page."""
        if not self._initial_data:
            self._initial_data = initial_data(self.html, self.playlist_url, self._page_info)
        return self._initial_data

    @property
    def yt_api_key(self) -> str:
        if not self._ytcfg:
            self._ytcfg = get_ytcfg(self.html, self.playlist_url, self._page_info)
        return self._ytcfg.get("INNERTUBE_API_KEY", "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8")

    @property
    def title(self) -> Optional[str]:
        if not self._title:
            try:
                self._title = self.data["metadata"]["playlistMetadataRenderer"]["title"]
            except (KeyError, TypeError):
                pass
        return self._title

    @property
    def thumbnail_url(self) -> Optional[str]:
        """The playlist's own thumbnail, else the first video's thumbnail, else ``None``."""
        if not self._thumbnail_url:
            self._thumbnail_url = self._page_thumbnail()
            if not self._thumbnail_url:
                try:
                    first = next(iter(self.videos), None)
                except ListingError as exc:  # a private or missing playlist
                    logger.warning("no thumbnail of playlist %s: %s", self._playlist_id, exc)
                    return None
                if first:
                    self._thumbnail_url = f"https://img.youtube.com/vi/{first.video_id}/hqdefault.jpg"
        return self._thumbnail_url

    def _page_thumbnail(self) -> Optional[str]:
        data = self.data
        candidates = (
            lambda: data["sidebar"]["playlistSidebarRenderer"]["items"][0][
                "playlistSidebarPrimaryInfoRenderer"]["thumbnailRenderer"][
                "playlistVideoThumbnailRenderer"]["thumbnail"]["thumbnails"],
            lambda: data["microformat"]["microformatDataRenderer"][
                "thumbnail"]["thumbnails"],
        )
        for get in candidates:
            try:
                return get()[-1]["url"]
            except (KeyError, IndexError, TypeError):
                continue
        return None

    @staticmethod
    def _extract_video_ids(raw: str) -> Tuple[List[str], Optional[str]]:
        """Parse a playlist response and return (video_ids, continuation_token)."""
        entries, continuation = Playlist._extract_entries(raw)
        return [entry[0] for entry in entries], continuation

    @staticmethod
    def _extract_entries(raw: str) -> Tuple[List[Tuple[str, Optional[int], Optional[str]]], Optional[str]]:
        """Parse a playlist response and return ((video_id, duration_seconds, title)
        entries, continuation_token)."""
        data = json_of("playlist continuation", raw) if isinstance(raw, str) else raw
        continuation = None
        items = None
        try:
            sections = data["contents"]["twoColumnBrowseResultsRenderer"]["tabs"][0][
                "tabRenderer"]["content"]["sectionListRenderer"].get("contents", [])
        except (KeyError, IndexError, TypeError):
            sections = None
        for section in sections or []:
            continuation = continuation or _continuation_token(section)
            if items is not None:
                continue
            try:
                contents = section["itemSectionRenderer"]["contents"]
            except (KeyError, TypeError):
                continue
            if contents and "playlistVideoListRenderer" in contents[0]:
                items = contents[0]["playlistVideoListRenderer"].get("contents", [])
            elif any("lockupViewModel" in c for c in contents):
                items = contents
        if items is None:
            if sections is not None:
                kinds = _kinds(sections)
                if _MESSAGES & kinds or all(map(_holds_nothing, sections)):
                    _check_alerts(data)
                    return [], None
                raise ListingError("a playlist page holds no known list")
            if isinstance(data, dict) and "contents" in data:
                raise ListingError("a playlist page holds no known list")
            items = _continuation_items(data)

        if items:
            token = _continuation_token(items[-1])
            if token:
                continuation = token
                items = items[:-1]

        entries = []
        seen = set()
        for item in items:
            vid_id = (item.get("playlistVideoRenderer", {}).get("videoId")
                      or item.get("lockupViewModel", {}).get("contentId"))
            if vid_id and vid_id not in seen:
                entries.append((vid_id, duration_from_item(item), title_from_item(item)))
                seen.add(vid_id)
            elif not vid_id:
                logger.debug("skipped a playlist item: %s", list(item))
        if items and not entries and not any(_KNOWN_ITEMS & item.keys() for item in items):
            raise ListingError("a playlist page holds no known item")
        if not items and "contents" in data:
            _check_alerts(data)
        return entries, continuation

    def _continuation_post(self, token: str) -> str:
        """POST a continuation token to the browse endpoint and return raw JSON text."""
        url = f"{_BROWSE_URL}?key={self.yt_api_key}"
        return _request("playlist continuation", lambda: self._session.post(url, json={
            "continuation": token,
            "context": _BROWSE_CONTEXT,
        }, timeout=self._timeout)).text

    def _entry_generator(self) -> Iterable[Tuple[str, Optional[int], Optional[str]]]:
        entries, continuation = self._extract_entries(json.dumps(self.data))
        read = bool(entries)
        yield from entries
        while continuation:
            raw = self._continuation_post(continuation)
            try:
                entries, continuation = self._extract_entries(raw)
            except ListingError as exc:
                if not read:
                    raise
                logger.warning("playlist %s ends early: %s", self._playlist_id, exc)
                return
            read = read or bool(entries)
            yield from entries

    def _video_id_generator(self) -> Iterable[str]:
        for entry in self._entry_generator():
            yield entry[0]

    @property
    def video_urls(self) -> List[str]:
        return [f"https://www.youtube.com/watch?v={vid}" for vid in self._video_id_generator()]

    @property
    def videos(self) -> Iterable[Video]:
        for vid_id, duration, title in self._entry_generator():
            yield Video(vid_id, title=title, duration_seconds=duration)

    def __repr__(self) -> str:
        return f"<Playlist {self._playlist_id!r} title={self.title!r}>"


class PodcastPreview:
    """A podcast show card from a channel's Podcasts tab."""

    def __init__(self, title: str, playlist_id: str, episode_count: str = "",
                 last_updated: str = "", thumbnail_url: str = "") -> None:
        self.title: str = title
        self.playlist_id: str = playlist_id
        self.episode_count: str = episode_count
        self.last_updated: str = last_updated
        self.thumbnail_url: str = thumbnail_url
        # session of the Channel that produced this card; get() reuses it
        self._session: Optional[object] = None
        self._timeout: float = 30

    @property
    def playlist_url(self) -> str:
        return f"https://www.youtube.com/playlist?list={self.playlist_id}"

    def get(self) -> "Playlist":
        """Return a full ``Playlist`` for this podcast's episode list."""
        return Playlist(self.playlist_url, session=self._session, **limit_of(self._timeout))

    @property
    def as_dict(self) -> dict:
        return {
            "title": self.title,
            "playlistId": self.playlist_id,
            "url": self.playlist_url,
            "episodeCount": self.episode_count,
            "lastUpdated": self.last_updated,
            "image": self.thumbnail_url,
        }

    def __repr__(self) -> str:
        return f"<PodcastPreview {self.title!r} episodes={self.episode_count!r}>"


class Channel:
    """YouTube Channel — fetches metadata, videos, shorts, live streams, and playlists."""

    _timeout: float = 30  # an object built without the constructor

    def __init__(self, url: str, language: str = "en-US,en;q=0.9",
                 session: Optional[object] = None,
                 family: Optional[str] = None,
                 timeout: float = 30) -> None:
        self._channel_uri = channel_name(url)
        self.language = language
        self.channel_url = f"https://www.youtube.com{self._channel_uri}"
        self.videos_url = self.channel_url + "/videos"
        self.shorts_url = self.channel_url + "/shorts"
        self.streams_url = self.channel_url + "/streams"
        self.playlists_url = self.channel_url + "/playlists"
        self.podcasts_url = self.channel_url + "/podcasts"

        self._html_cache: dict = {}
        self._page_infos: dict = {}
        self._initial_data_cache: dict = {}
        self._ytcfg: Optional[dict] = None
        self._visitor_data: Optional[str] = None
        self._session = session if session is not None else _new_session(family)
        self._timeout = timeout

    def _get_html(self, url: str) -> str:
        """Fetch ``url`` (memoised per-instance) with consent cookies set."""
        if url not in self._html_cache:
            resp = _request(f"channel page {url}", lambda: self._session.get(
                url,
                headers={**_YT_HEADERS, "Accept-Language": self.language},
                cookies=_YT_COOKIES,
                timeout=self._timeout,
            ), item=True)
            self._page_infos[url], self._html_cache[url] = page_info(resp, url), resp.text
        return self._html_cache[url]

    def _get_data(self, url: str) -> dict:
        """Return parsed ``ytInitialData`` for ``url``, fetched and cached on demand."""
        if url not in self._initial_data_cache:
            self._initial_data_cache[url] = initial_data(self._get_html(url), url, self._page_infos.get(url))
        return self._initial_data_cache[url]

    @property
    def _metadata_renderer(self) -> dict:
        return self._get_data(self.channel_url).get(
            "metadata", {}
        ).get("channelMetadataRenderer", {})

    @property
    def _page_header(self) -> dict:
        data = self._get_data(self.channel_url)
        return (data.get("header", {})
                    .get("pageHeaderRenderer", {})
                    .get("content", {})
                    .get("pageHeaderViewModel", {}))

    def _header_metadata_texts(self) -> List[str]:
        """Flatten ``pageHeaderViewModel`` metadata rows into a list of strings."""
        rows = (self._page_header
                    .get("metadata", {})
                    .get("contentMetadataViewModel", {})
                    .get("metadataRows", []))
        texts = []
        for row in rows:
            for part in row.get("metadataParts", []):
                t = part.get("text", {}).get("content", "")
                if t:
                    texts.append(t)
        return texts

    @property
    def channel_name(self) -> str:
        return self._metadata_renderer.get("title", "")

    @property
    def channel_id(self) -> str:
        return self._metadata_renderer.get("externalId", "")

    @property
    def vanity_url(self) -> Optional[str]:
        return self._metadata_renderer.get("vanityChannelUrl")

    @property
    def description(self) -> str:
        hdr_desc = (self._page_header
                        .get("description", {})
                        .get("descriptionPreviewViewModel", {})
                        .get("description", {})
                        .get("content", ""))
        return hdr_desc or self._metadata_renderer.get("description", "")

    @property
    def subscribers(self) -> str:
        """Subscriber count label, e.g. '12.3M subscribers'."""
        for t in self._header_metadata_texts():
            if "subscriber" in t.lower():
                return t
        return ""

    @property
    def video_count_label(self) -> str:
        """Video count label, e.g. '2.3K videos'."""
        for t in self._header_metadata_texts():
            if "video" in t.lower():
                return t
        return ""

    @property
    def thumbnail_url(self) -> str:
        thumbs = self._metadata_renderer.get("avatar", {}).get("thumbnails", [])
        return thumbs[0]["url"] if thumbs else ""

    @property
    def keywords(self) -> List[str]:
        """Channel tags / keywords as a list of strings."""
        return self._parse_keywords(self._metadata_renderer)

    @staticmethod
    def _parse_keywords(metadata: dict) -> List[str]:
        raw = metadata.get("keywords", "")
        if isinstance(raw, list):
            return raw
        # older response format: space-separated, quoted phrases
        import shlex
        try:
            return shlex.split(raw) if raw else []
        except Exception:
            return raw.split() if raw else []

    @property
    def available_countries(self) -> List[str]:
        """ISO country codes where this channel is available."""
        return self._metadata_renderer.get("availableCountryCodes", [])

    @property
    def rss_url(self) -> str:
        """RSS feed URL for this channel's uploads."""
        return self._metadata_renderer.get("rssUrl", "")

    @property
    def title(self) -> str:
        return self.channel_name

    @property
    def yt_api_key(self) -> str:
        if not self._ytcfg:
            self._ytcfg = get_ytcfg(self._get_html(self.channel_url), self.channel_url,
                                    self._page_infos.get(self.channel_url))
        return self._ytcfg.get("INNERTUBE_API_KEY", "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8")

    def _continuation_post(self, token: str) -> str:
        """POST a browse continuation; ``visitorData`` is required for newer feeds."""
        url = f"{_BROWSE_URL}?key={self.yt_api_key}"
        resp = _request("channel continuation", lambda: self._session.post(url, json={
            "continuation": token,
            "context": _browse_context(self.language),
            **({"visitorData": self._visitor_data} if self._visitor_data else {}),
        }, timeout=self._timeout))
        return resp.text

    # ------------------------------------------------------------------
    # Video item parsing
    # ------------------------------------------------------------------

    @staticmethod
    def _video_id_from_item(item: dict) -> Optional[str]:
        """Pull the videoId from any of the renderer shapes YouTube uses for grid items."""
        content = item.get("richItemRenderer", {}).get("content", {})
        if "videoRenderer" in content:
            return content["videoRenderer"].get("videoId")
        if "reelItemRenderer" in content:
            return content["reelItemRenderer"].get("videoId")
        if "lockupViewModel" in content:
            return content["lockupViewModel"].get("contentId")
        if "shortsLockupViewModel" in content:
            return (content["shortsLockupViewModel"].get("onTap", {}).get("innertubeCommand", {})
                    .get("reelWatchEndpoint", {}).get("videoId"))
        return None

    @staticmethod
    def _title_from_item(item: dict) -> Optional[str]:
        """Pull the title from a videoRenderer or lockupViewModel grid item."""
        content = item.get("richItemRenderer", {}).get("content", {})
        runs = content.get("videoRenderer", {}).get("title", {}).get("runs", [])
        if runs:
            return runs[0].get("text")
        short = content.get("shortsLockupViewModel")
        if short:
            return short.get("overlayMetadata", {}).get("primaryText", {}).get("content")
        lvm = content.get("lockupViewModel", {})
        return (lvm.get("metadata", {})
                   .get("lockupMetadataViewModel", {})
                   .get("title", {})
                   .get("content"))

    @staticmethod
    def _description_from_item(item: dict) -> str:
        """Return description snippet text from a videoRenderer item, or empty string."""
        content = item.get("richItemRenderer", {}).get("content", {})
        runs = (content.get("videoRenderer", {})
                       .get("descriptionSnippet", {})
                       .get("runs", []))
        return " ".join(r.get("text", "") for r in runs).strip()

    @staticmethod
    def _is_live_from_item(item: dict) -> bool:
        """True if the item carries a LIVE badge in either renderer shape."""
        content = item.get("richItemRenderer", {}).get("content", {})
        for badge in content.get("videoRenderer", {}).get("badges", []):
            if "LIVE" in badge.get("metadataBadgeRenderer", {}).get("style", ""):
                return True
        for overlay in (content.get("lockupViewModel", {})
                                .get("contentImage", {})
                                .get("thumbnailViewModel", {})
                                .get("overlays", [])):
            for badge in overlay.get("thumbnailBottomOverlayViewModel", {}).get("badges", []):
                if "LIVE" in badge.get("thumbnailBadgeViewModel", {}).get("badgeStyle", ""):
                    return True
        return False

    @staticmethod
    def _metadata_rows_from_item(item: dict) -> List[str]:
        """Return flat list of metadata text strings from lockupViewModel or videoRenderer."""
        content = item.get("richItemRenderer", {}).get("content", {})
        # lockupViewModel: rows → parts → text.content
        lvm = content.get("lockupViewModel", {})
        if lvm:
            rows = (lvm.get("metadata", {})
                       .get("lockupMetadataViewModel", {})
                       .get("metadata", {})
                       .get("contentMetadataViewModel", {})
                       .get("metadataRows", []))
            texts = []
            for row in rows:
                for part in row.get("metadataParts", []):
                    t = part.get("text", {}).get("content", "")
                    if t:
                        texts.append(t)
            return texts
        short = content.get("shortsLockupViewModel")
        if short:
            views = short.get("overlayMetadata", {}).get("secondaryText", {}).get("content")
            return [views] if views else []
        # videoRenderer: publishedTimeText + shortViewCountText
        vr = content.get("videoRenderer", {})
        texts = []
        svc = vr.get("shortViewCountText", {}).get("simpleText", "")
        if svc and "view" not in svc.lower():  # search results give a bare "831K"
            svc = vr.get("viewCountText", {}).get("simpleText", "")
        if svc:
            texts.append(svc)
        pt = vr.get("publishedTimeText", {}).get("simpleText", "")
        if pt:
            texts.append(pt)
        return texts

    def _extract_items(self, raw_json: str, tab_suffix: str,
                       channel_tags: Optional[List[str]] = None) -> Tuple[List[Video], Optional[str]]:
        data = json_of("channel continuation", raw_json) if isinstance(raw_json, str) else raw_json

        if isinstance(data, dict) and "contents" in data:  # the first page
            tabs = _browse_tabs(data)
            tab = next((t for t in tabs if _tab_name(t) == tab_suffix), None)
            if tab is None and not any(map(_tab_name, tabs)):
                raise ListingError("the tabs of the page have no address")
            # YouTube answers with another tab for a tab that a channel lacks
            if tab is None or ("content" not in tab and not tab.get("selected")):
                return [], None
            content = tab.get("content", {})
            if "richGridRenderer" not in content:
                if (_MESSAGES & _kinds(content.get("sectionListRenderer", {}).get("contents", []))
                        or _holds_nothing(content)):
                    _check_alerts(data)
                    return [], None
                raise ListingError(f"the {tab_suffix} tab holds no known list")
            items = content["richGridRenderer"].get("contents", [])
            if not items:
                _check_alerts(data)
            try:
                self._visitor_data = (
                    data["responseContext"]
                    ["webResponseContextExtensionData"]
                    ["ytConfigData"]["visitorData"]
                )
            except (KeyError, TypeError):
                pass
        else:
            items = _continuation_items(data)

        if not items:
            return [], None

        continuation = _continuation_token(items[-1])
        if continuation:
            items = items[:-1]

        videos = []
        seen = set()
        for item in items:
            vid_id = self._video_id_from_item(item)
            if not vid_id:
                logger.debug("skipped a %s item: %s", tab_suffix, list(item))
            if not vid_id or vid_id in seen:
                continue
            seen.add(vid_id)
            videos.append(self._video_from_item(item, vid_id, channel_tags))
        if items and not videos and not any(_KNOWN_ITEMS & item.keys() for item in items):
            raise ListingError(f"a page of the {tab_suffix} tab holds no known item")
        return videos, continuation

    def _video_from_item(self, item: dict, vid_id: str,
                         channel_tags: Optional[List[str]]) -> Video:
        meta = self._metadata_rows_from_item(item)
        # heuristic: "X views" comes before the date string
        view_count = next((t for t in meta if "view" in t.lower()), "")
        published_time = next((t for t in meta if "view" not in t.lower()), "")
        return Video(
            video_id=vid_id,
            title=self._title_from_item(item),
            is_live=self._is_live_from_item(item),
            view_count=view_count,
            published_time=published_time,
            channel_tags=channel_tags or [],
            description=self._description_from_item(item),
            duration_seconds=duration_from_item(item),
        )

    def _video_generator(self, page_url: str) -> Iterable[Video]:
        """Yield ``Video`` objects from a channel tab, paging via continuations."""
        tab_suffix = page_url.rsplit("/", 1)[-1]
        data = self._get_data(page_url)
        tags = self.keywords
        videos, continuation = self._extract_items(data, tab_suffix, channel_tags=tags)
        read = bool(videos)
        yield from videos
        while continuation:
            raw = self._continuation_post(continuation)
            try:
                videos, continuation = self._extract_items(raw, tab_suffix, channel_tags=tags)
            except ListingError as exc:
                if not read:
                    raise
                logger.warning("the %s tab of %s ends early: %s", tab_suffix, self.channel_url, exc)
                return
            read = read or bool(videos)
            yield from videos

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def _search_items(self, sections: list, channel_tags: List[str]) -> Tuple[List[Video], Optional[str]]:
        """Videos and continuation token of one page of search results.

        Raises ``ListingError`` for a page that holds no result and no message
        that the parser knows: it is not a page without a match.
        """
        videos, continuation, known = [], None, False
        for section in sections:
            continuation = continuation or _continuation_token(section)
            for result in section.get("itemSectionRenderer", {}).get("contents", []):
                known = known or bool(_SEARCH_ENTRIES & result.keys())
                if result.get("lockupViewModel", {}).get("contentType", "LOCKUP_CONTENT_TYPE_VIDEO") != "LOCKUP_CONTENT_TYPE_VIDEO":
                    continue  # a playlist among the results
                # the parsers of the channel tabs read this wrapper
                item = {"richItemRenderer": {"content": result}}
                vid_id = self._video_id_from_item(item)
                if vid_id:
                    videos.append(self._video_from_item(item, vid_id, channel_tags))
        if not known:
            raise ListingError("a search page holds no known result")
        return videos, continuation

    def _first_search_page(self, url: str) -> Tuple[List[Video], Optional[str], List[str]]:
        data = self._get_data(url)
        tabs = data["contents"]["twoColumnBrowseResultsRenderer"]["tabs"]
        sections = next((t["expandableTabRenderer"]["content"]["sectionListRenderer"]["contents"]
                         for t in tabs if "expandableTabRenderer" in t), None)
        tags = self._parse_keywords(data.get("metadata", {}).get("channelMetadataRenderer", {}))
        # take the key and visitor data from this page: no second page is read
        self._visitor_data = (data.get("responseContext", {})
                                  .get("webResponseContextExtensionData", {})
                                  .get("ytConfigData", {}).get("visitorData"))
        return (*self._search_items(sections, tags), tags)

    def _search_generator(self, query: str) -> Iterable[Video]:
        url = f"{self.channel_url}/search?query={quote_plus(query)}"
        seen = set()
        # a TypeError that leaves a generator is swallowed by list(), so no
        # error of an odd page may leave as it is
        try:
            videos, continuation, tags = self._first_search_page(url)
            while True:
                for video in videos:  # YouTube repeats results across pages
                    if video.video_id not in seen:
                        seen.add(video.video_id)
                        yield video
                if not continuation:
                    return
                if not self._ytcfg:
                    self._ytcfg = get_ytcfg(self._get_html(url), url, self._page_infos.get(url))
                page = json_of("channel search", self._continuation_post(continuation))
                videos, continuation = self._search_items(
                    page["onResponseReceivedActions"][0]["appendContinuationItemsAction"]["continuationItems"],
                    tags)
        except CALLER_ERRORS:
            raise
        except Unavailable as exc:
            if not isinstance(exc, ValueError):
                raise
            # a block page in place of JSON, which raised ListingError before
            raise also(Unavailable, ListingError)(f"Cannot read a search page of {url}: {exc}") from exc
        except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
            raise ListingError(f"Cannot read a search page of {url}: {exc!r}") from exc

    def search(self, query: str) -> Iterable[Video]:
        """Videos of this channel that match ``query``, as YouTube ranks them.

        Pages are fetched as the results are read. A query without a match
        gives nothing; a page that cannot be read raises.
        """
        if not query.strip():
            return DeferredGeneratorList(iter(()))
        return DeferredGeneratorList(self._search_generator(query))

    # ------------------------------------------------------------------
    # Public video/stream properties
    # ------------------------------------------------------------------

    @property
    def videos(self) -> Iterable[Video]:
        """Yield Video objects for all videos in this channel."""
        return DeferredGeneratorList(self._video_generator(self.videos_url))

    @property
    def shorts(self) -> Iterable[Video]:
        """Yield Video objects for Shorts in this channel."""
        return DeferredGeneratorList(self._video_generator(self.shorts_url))

    @property
    def streams(self) -> Iterable[Video]:
        """Yield Video objects from the channel's /streams tab (past and current livestreams).

        Maps to ``/@handle/streams`` — a paginated browse tab that lists all
        livestream uploads, including recordings of ended streams.
        For the single currently on-air stream use :attr:`live`.
        """
        return DeferredGeneratorList(self._video_generator(self.streams_url))

    @property
    def live(self) -> Optional[Video]:
        """Return the currently on-air live stream, or None if the channel is offline.

        Maps to ``/@handle/live``, which YouTube redirects to the active livestream
        watch page.  If no stream is live YouTube redirects to a regular video or
        the channel home — both cases return ``None``.

        For a paginated list of all livestream uploads use :attr:`streams`.
        """
        url = self.channel_url + "/live"
        try:
            data = self._get_data(url)
        except Exception:
            return None

        ep = (data.get("currentVideoEndpoint", {})
                  .get("watchEndpoint", {}))
        video_id = ep.get("videoId")
        if not video_id:
            return None

        # Confirm this is actually a live stream, not a redirect to a regular video.
        # videoDetails.isLiveContent is set on live and live-replay pages.
        # playerMicroformat.liveBroadcastDetails.isLiveNow is set only while streaming.
        is_live_content = (
            data.get("videoDetails", {}).get("isLiveContent")
            or data.get("microformat", {})
                   .get("playerMicroformatRenderer", {})
                   .get("liveBroadcastDetails", {})
                   .get("isLiveNow")
        )
        if not is_live_content:
            return None

        # Extract title from videoPrimaryInfoRenderer
        title = ""
        try:
            contents = (data["contents"]["twoColumnWatchNextResults"]
                            ["results"]["results"]["contents"])
            for block in contents:
                pvir = block.get("videoPrimaryInfoRenderer", {})
                if pvir:
                    runs = pvir.get("title", {}).get("runs", [])
                    title = "".join(r.get("text", "") for r in runs)
                    break
        except (KeyError, TypeError):
            pass

        channel_tags = self.keywords
        return Video(
            video_id=video_id,
            title=title,
            is_live=True,
            channel_tags=channel_tags,
        )

    # ------------------------------------------------------------------
    # Playlists
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_playlist_ids(data: dict) -> Tuple[List[str], Optional[str]]:
        """Return (playlist_ids, continuation_token) from a channel /playlists response."""
        tabs = _browse_tabs(data)
        playlists = []
        try:
            for tab in tabs:
                content = tab.get("content", {})
                if "sectionListRenderer" not in content:
                    continue
                for c in content["sectionListRenderer"]["contents"][0][
                        "itemSectionRenderer"]["contents"]:
                    if "shelfRenderer" in c:
                        playlists = c["shelfRenderer"]["content"][
                            "horizontalListRenderer"]["items"]
                        break
                    elif "gridRenderer" in c:
                        playlists = c["gridRenderer"]["items"]
                        break
                if playlists:
                    break
        except (KeyError, IndexError, TypeError):
            pass

        continuation = _continuation_token(playlists[-1]) if playlists else None
        if continuation:
            playlists = playlists[:-1]

        ids = []
        for p in playlists:
            playlist_id = (p.get("gridPlaylistRenderer", {}).get("playlistId")
                           or p.get("lockupViewModel", {}).get("contentId"))
            if playlist_id:
                ids.append(playlist_id)
            else:
                logger.debug("skipped a playlists item: %s", list(p))
        tab = next((t for t in tabs if _tab_name(t) == "playlists" and "content" in t), None)
        if not ids and tab is not None:
            kinds = _kinds(tab["content"].get("sectionListRenderer", {}).get("contents", []))
            if not (_MESSAGES & kinds or _holds_nothing(tab["content"])) and (
                    playlists or not {"gridRenderer", "shelfRenderer"} & kinds):
                raise ListingError("the playlists tab holds no known list")
            _check_alerts(data)
        return ids, continuation

    def _playlist_generator(self) -> Iterable[Playlist]:
        """Yield ``Playlist`` objects scraped from the channel's /playlists tab."""
        data = self._get_data(self.playlists_url)
        ids, _ = self._extract_playlist_ids(data)
        for pid in ids:
            yield Playlist(f"https://www.youtube.com/playlist?list={pid}",
                           session=self._session, **limit_of(self._timeout))

    @property
    def playlist_urls(self) -> List[str]:
        data = self._get_data(self.playlists_url)
        ids, _ = self._extract_playlist_ids(data)
        return [f"https://www.youtube.com/playlist?list={pid}" for pid in ids]

    @property
    def playlists(self) -> Iterable[Playlist]:
        """Yield Playlist objects for all playlists in this channel."""
        return DeferredGeneratorList(self._playlist_generator())

    # ------------------------------------------------------------------
    # Podcasts
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_podcast_item(lvm: dict) -> Optional["PodcastPreview"]:
        """Build a ``PodcastPreview`` from a lockupViewModel on the Podcasts tab."""
        import re as _re
        meta = lvm.get("metadata", {}).get("lockupMetadataViewModel", {})
        title = meta.get("title", {}).get("content", "")
        rows = (meta.get("metadata", {})
                    .get("contentMetadataViewModel", {})
                    .get("metadataRows", []))
        last_updated = ""
        for row in rows:
            for part in row.get("metadataParts", []):
                t = part.get("text", {}).get("content", "")
                if t and t.lower() != "view full podcast":
                    last_updated = t
        # Episode count is in the thumbnail badge
        episode_count = ""
        primary = (lvm.get("contentImage", {})
                      .get("collectionThumbnailViewModel", {})
                      .get("primaryThumbnail", {})
                      .get("thumbnailViewModel", {}))
        for overlay in primary.get("overlays", []):
            for badge in overlay.get("thumbnailOverlayBadgeViewModel", {}).get("thumbnailBadges", []):
                episode_count = badge.get("thumbnailBadgeViewModel", {}).get("text", "")
        # Thumbnail URL
        sources = primary.get("image", {}).get("sources", [])
        thumbnail_url = sources[0].get("url", "") if sources else ""
        # Playlist ID from onTap command URL
        url_path = (lvm.get("rendererContext", {})
                       .get("commandContext", {})
                       .get("onTap", {})
                       .get("innertubeCommand", {})
                       .get("commandMetadata", {})
                       .get("webCommandMetadata", {})
                       .get("url", ""))
        m = _re.search(r"list=([^&]+)", url_path)
        playlist_id = m.group(1) if m else ""
        if not playlist_id:
            return None
        return PodcastPreview(
            title=title,
            playlist_id=playlist_id,
            episode_count=episode_count,
            last_updated=last_updated,
            thumbnail_url=thumbnail_url,
        )

    def _podcast_generator(self) -> Iterable["PodcastPreview"]:
        data = self._get_data(self.podcasts_url)
        for tab in _browse_tabs(data):
            if _tab_name(tab) != "podcasts" or "content" not in tab:
                continue
            content = tab["content"]
            if "richGridRenderer" not in content:
                if (_MESSAGES & _kinds(content.get("sectionListRenderer", {}).get("contents", []))
                        or _holds_nothing(content)):
                    _check_alerts(data)
                    continue
                raise ListingError("the podcasts tab holds no known list")
            items = content["richGridRenderer"].get("contents", [])
            if not items:
                _check_alerts(data)
            known = not items
            for item in items:
                lvm = item.get("richItemRenderer", {}).get("content", {}).get("lockupViewModel", {})
                pod = self._parse_podcast_item(lvm) if lvm else None
                known = known or bool(pod) or bool(_KNOWN_ITEMS & item.keys())
                if pod:
                    pod._session, pod._timeout = self._session, self._timeout
                    yield pod
                else:
                    logger.debug("skipped a podcasts item: %s", list(item))
            if not known:
                raise ListingError("the podcasts tab holds no known item")

    @property
    def podcasts(self) -> Iterable["PodcastPreview"]:
        """Yield PodcastPreview objects for each show on the Podcasts tab."""
        return DeferredGeneratorList(self._podcast_generator())

    @property
    def as_dict(self) -> dict:
        return {
            "channelId": self.channel_id,
            "title": self.title,
            "image": self.thumbnail_url,
            "url": self.channel_url,
            "description": self.description,
            "subscribers": self.subscribers,
            "video_count": self.video_count_label,
            "keywords": self.keywords,
            "rss_url": self.rss_url,
        }

    def __repr__(self) -> str:
        return f"<Channel {self._channel_uri!r}>"
