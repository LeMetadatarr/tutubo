"""A page without ytInitialData is named in the error."""
import pytest

from tutubo.channel import Channel


class Reply:
    status_code = 200
    headers = {}
    url = "https://www.youtube.com/@x"
    text = "<html><title>Before you continue</title></html>"

    def raise_for_status(self):
        pass


class Site:
    def get(self, url, **kwargs):
        return Reply()


def test_the_error_names_the_page():
    channel = Channel("https://www.youtube.com/@x", session=Site())
    with pytest.raises(Exception, match=r"youtube\.com/@x.*Before you continue"):
        channel._get_data(channel.channel_url)
