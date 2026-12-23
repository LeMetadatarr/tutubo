"""A page without ytInitialData or ytcfg is named in the error."""
import pytest

from tutubo.captions import list_caption_tracks
from tutubo.channel import Channel, Playlist

FINAL = "https://consent.youtube.com/m"


class Reply:
    status_code = 203
    headers = {}
    url = FINAL
    text = '<html><title dir="ltr">Before you continue</title></html>'

    def raise_for_status(self):
        pass


class Site:
    def get(self, url, **kwargs):
        return Reply()


DETAILS = r" https://consent\.youtube\.com/m \(status 203, title 'Before you continue'\)"


def channel():
    return Channel("https://www.youtube.com/@x", session=Site())


def playlist():
    return Playlist("https://www.youtube.com/playlist?list=PLx", session=Site())


@pytest.mark.parametrize("read, start", [
    (lambda: channel()._get_data("https://www.youtube.com/@x"), "ytInitialData"),
    (lambda: channel().yt_api_key, "ytcfg"),
    (lambda: playlist().data, "ytInitialData"),
    (lambda: playlist().yt_api_key, "ytcfg"),
    (lambda: list_caption_tracks("abcdefghijk", session=Site()), "ytInitialPlayerResponse"),
])
def test_the_error_names_the_page(read, start):
    with pytest.raises(Exception, match=start + " not found in page HTML" + DETAILS):
        read()
