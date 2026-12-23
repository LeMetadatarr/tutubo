"""``Playlist.videos`` gives the titles that the playlist page shows.

The fixtures are recorded playlist pages.
"""
import json

from tutubo.channel import Playlist

LOCKUP = "playlist_lockupviewmodel_PLtmNpo8LSL8ZUANvP8S54oAkURYsLFr9V"


def _playlist(data):
    html = (f"<script>var ytInitialData = {json.dumps(data)};</script>"
            '<script>ytcfg.set({"INNERTUBE_API_KEY": "K"});</script>')

    class _Resp:
        text = html
        status_code = 200

        def raise_for_status(self):
            pass

    class _Session:
        def get(self, *a, **kw):
            return _Resp()

        def post(self, *a, **kw):
            resp = _Resp()
            resp.text = '{"onResponseReceivedActions": [{"appendContinuationItemsAction": {"continuationItems": []}}]}'  # the last page of the list
            return resp

    return Playlist("https://www.youtube.com/playlist?list=PL1",
                    session=_Session())


def test_lockup_view_models_give_titles(load_fixture):
    data = load_fixture(LOCKUP)
    videos = list(_playlist(data).videos)
    assert len(videos) == 31
    assert videos[0].title == "Horror Short Film \u201cA Father's Day\u201d | ALTER"
    assert all(v.title for v in videos)


def test_playlist_video_renderers_give_titles():
    items = [
        {"playlistVideoRenderer": {"videoId": "a", "title": {
            "runs": [{"text": "First "}, {"text": "part"}]}}},
        {"playlistVideoRenderer": {"videoId": "b", "title": {
            "simpleText": "Second"}}},
        {"playlistVideoRenderer": {"videoId": "c"}},
    ]
    page = {"contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {
        "content": {"sectionListRenderer": {"contents": [{"itemSectionRenderer": {
            "contents": [{"playlistVideoListRenderer": {"contents": items}}]}}]}}}}]}}}
    assert [v.title for v in _playlist(page).videos] == ["First part", "Second", None]
