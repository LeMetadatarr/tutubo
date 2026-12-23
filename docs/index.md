# tutubo

A YouTube and YouTube Music metadata library. It searches videos, music tracks, albums, artists, podcasts, and channels, and returns rich per-item metadata with content-type classification. tutubo has no pytube dependency.

## Errors

A failed request or reply in a channel, a playlist, a video search or a caption listing raises a class of `tutubo.errors`. All of them are a `TutuboError`.

| Class | Meaning |
| --- | --- |
| `NotFound` | YouTube answered HTTP 404 or 410 for a page. It has `status` |
| `Unavailable` | No usable answer: time limit, connection, 429, 5xx or a block page. It has `status` and `retry_after` |
| `AccessDenied` | HTTP 401 or 403 without a block page. A subclass of `Unavailable` |
| `UnreadableReply` | The parser does not know the reply, or YouTube answered HTTP 400, or the reply holds a number or a depth over the limit of Python. `ListingError` is one |

A malformed address or header is a fault of the caller, not `Unavailable`: a channel or playlist raises the error of the request library, a search a `RuntimeError` and a caption listing a `CaptionError`.

An error that a `raise_for_status` hook of a session raises with its reply follows the table. An error without an HTTP error status has no `status`.

A bot challenge that `CloudflareSession` cannot pass is `Unavailable`, also a `RuntimeError`.

An error is also an instance of the class of the request library or of the parser, such as `requests.HTTPError` or `RuntimeError`. `YoutubeMusicSearch` raises the errors of `ytmusicapi`.

## Overview

tutubo queries YouTube and YouTube Music search endpoints and channel pages, and returns typed Python objects. All metadata comes from search results or channel tabs. tutubo fetches a video's own page only when you call `.get()`.

## Key classes

| Class | Purpose | Source |
|---|---|---|
| `YoutubeSearch` | Search YouTube by query, yield typed results | `tutubo/search.py:37` |
| `VideoPreview` | Video result from a YouTube search | `tutubo/models.py:192` |
| `ChannelPreview` | Channel result from a YouTube search | `tutubo/models.py:109` |
| `PlaylistPreview` | Playlist result from a YouTube search | `tutubo/models.py:28` |
| `MusicTrack` | Track result from YouTube Music search | `tutubo/ytmus.py` |
| `MusicAlbum` | Album result from YouTube Music search | `tutubo/ytmus.py` |
| `MusicArtist` | Artist result from YouTube Music search | `tutubo/ytmus.py` |
| `Channel` | Full channel object with tab iteration | `tutubo/channel.py` |
| `Playlist` | Playlist object with video iteration | `tutubo/channel.py` |
| `Video` | Video stub from a channel tab | `tutubo/channel.py` |
| `PodcastPreview` | Podcast show card from channel podcasts tab | `tutubo/channel.py` |
| `YoutubeMusicSearch` | Search YouTube Music catalogue, yield music entities | `tutubo/search.py:416` |
| `Category` (alias `ContentType`) | Single search-facet enum, collapsed from mediavocab's classification | `tutubo/classification.py` |
| `classify_video` | Multi-axis `ClassificationResult` from metadata | `mediavocab.text.classify_video` |

## Contents

- [Installation and quick start](../README.md)
- [Search API](search.md): `YoutubeSearch`, 24 factories, `YoutubeMusicSearch`
- [Models reference](models.md): all preview types, `Video`, `MusicTrack`, `MusicAlbum`, and more
- [Channel API](channel.md): `Channel`, `Playlist`, `PodcastPreview`, `Video`
- [Caption tracks](captions.md): `list_caption_tracks()`, `Video.caption_tracks()`, `original_tracks()`
- [Content classification](content_type.md): `Category` facets and the `classify_category` collapse
- [mediavocab integration](mediavocab.md): the `to_work()` / `to_release()` / `to_entity()` bridge
- [Transport](transport.md): pluggable session, `curl_cffi` stealth extra, `TUTUBO_TRANSPORT`
- [Locale system](locale.md): `.voc` files, the `lang=` parameter, `MEDIAVOCAB_LANG`
- [Downloading](downloading.md): `download()` and `download_playlist()` via yt-dlp
- [Fetching for a corpus](fetch.md): `python -m tutubo.fetch`, original audio and caption files
- [Use from an arrkit app](arrkit.md): the `tutubo` indexer and download client, music first
- [Channel feed](feed.md): the latest uploads of a channel in one request
- [Back-off](backoff.md): the bot-check pause every tutubo caller on a machine shares
- [Testing](testing.md): fixture-based offline test suite
