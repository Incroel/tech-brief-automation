import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from src.commons import commons_photos, is_commons_image

UPLOAD = "https://upload.wikimedia.org/wikipedia/commons/"
FILE = "https://commons.wikimedia.org/wiki/File:"
NAME = "Robot_arm_%281%29.jpg"
ORIGINAL = UPLOAD + "a/ab/" + NAME
THUMB = UPLOAD + "thumb/a/ab/" + NAME + "/1280px-" + NAME


def page(index=1, **overrides):
    fields = {
        "LicenseShortName": "Public domain",
        "License": "pd",
        "UsageTerms": "Public domain",
        "AttributionRequired": "false",
        "Copyrighted": "False",
        "Restrictions": "",
        **overrides,
    }
    info = {
        "width": 2400,
        "height": 1600,
        "mime": "image/jpeg",
        "url": ORIGINAL + "?utm_content=original",
        "thumburl": THUMB.replace("upload.", "thumb.") + "?utm_content=thumbnail",
        "descriptionurl": FILE + "Robot_arm_(1).jpg",
        "extmetadata": {key: {"value": value} for key, value in fields.items()},
    }
    return {"ns": 6, "index": index, "imageinfo": [info]}


class CommonsTests(unittest.TestCase):
    def test_asset_boundary(self):
        self.assertTrue(is_commons_image(ORIGINAL))
        self.assertTrue(is_commons_image(THUMB))
        for url in (
            ORIGINAL.replace("https:", "http:"),
            ORIGINAL.replace(".org/", ".org@evil.org/"),
            ORIGINAL.replace("commons/", "en/"),
            ORIGINAL + "?redirect=x",
            ORIGINAL.replace(NAME, "..%2fother.jpg"),
            ORIGINAL.replace(NAME, "%0aother.jpg"),
            ORIGINAL.replace(".jpg", ".svg"),
            THUMB.replace("1280px-", "1280px-another-"),
        ):
            with self.subTest(url=url):
                self.assertFalse(is_commons_image(url))

    @patch("src.commons._request")
    def test_search_order_license_and_urls(self, request):
        cc0 = page(
            2,
            LicenseShortName="CC0",
            License="cc0",
            UsageTerms="Creative Commons Zero, Public Domain Dedication",
            Copyrighted="True",
            LicenseUrl="http://creativecommons.org/publicdomain/zero/1.0/deed.en",
        )
        cc0["imageinfo"][0].update(
            width=1200,
            height=800,
            mime="image/png",
            url=UPLOAD + "b/b1/GPU.png",
            descriptionurl=FILE + "GPU.png",
        )
        request.return_value = {"query": {"pages": [cc0, None, page()]}}
        self.assertEqual(
            commons_photos("robot arm"),
            [
                (THUMB, FILE + NAME, "Public domain"),
                (UPLOAD + "b/b1/GPU.png", FILE + "GPU.png", "CC0"),
            ],
        )

    @patch("src.commons._request")
    def test_reject_ambiguous_rights_and_invalid_images(self, request):
        pages = [
            page(LicenseShortName="Public domain or CC BY"),
            page(License="cc-by-sa"),
            page(UsageTerms="Fair use"),
            page(Restrictions="personality"),
            page(AttributionRequired="true"),
            page(Attribution="Credit required"),
            page(NonFree="true"),
            page(Copyrighted="True"),
            page(LicenseUrl="https://example.org"),
        ]
        for key, value in (
            ("extmetadata", {}),
            ("extmetadata", {"License": None}),
            ("thumburl", "https://example.org/a.jpg"),
            ("descriptionurl", FILE + "Other.jpg"),
            ("url", "https://example.org/a.jpg"),
            ("width", 120),
            ("mime", "image/svg+xml"),
        ):
            candidate = page()
            candidate["imageinfo"][0][key] = value
            pages.append(candidate)
        request.return_value = {"query": {"pages": pages}}
        self.assertEqual(commons_photos("GPU"), [])

    @patch("src.commons._request")
    def test_filename_index_when_search_busy_or_empty(self, request):
        candidate = page()
        del candidate["index"]
        for result in (
            {"batchcomplete": True},
            {"error": {"code": "cirrussearch-too-busy-error"}},
        ):
            request.side_effect = [result, {"query": {"pages": [candidate]}}]
            self.assertEqual(commons_photos("robot arm")[0][0], THUMB)
            request.assert_called_with(
                generator="allimages", gaiprefix="Robot arm_", gailimit=25
            )

    @patch("src.commons.HTTPSConnection")
    def test_bounded_request_and_failures(self, connection):
        client = connection.return_value
        response = client.getresponse.return_value.__enter__.return_value
        response.status = 302
        self.assertEqual(commons_photos("data center"), [])
        response.read.assert_not_called()
        client.request.assert_called_once()
        path = client.request.call_args.args[1]
        params = parse_qs(urlsplit(path).query)
        self.assertEqual(params["gsrnamespace"], ["6"])
        self.assertIn('"data center" filetype:bitmap', params["gsrsearch"][0])
        self.assertEqual(params["iiurlwidth"], ["1280"])
        response.status = 200
        response.read.side_effect = [b"bad json", b" " * 150000, TimeoutError()]
        for _ in range(3):
            self.assertEqual(commons_photos("GPU"), [])
        response.read.assert_called_with(128 * 1024 + 1)
