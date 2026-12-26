import socket
import unittest
from unittest.mock import patch

import requests
from flask import Flask

from app import app as wsgi_app
from image_download_service import create_app
from image_download_service.downloader import (
    ALLOWED_CONTENT_TYPES,
    DownloadError,
    build_filename,
    validate_url,
)

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xcf"
    b"\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00\x00\x00\x00IEND\xaeB`\x82"
)
PUBLIC_IP = "93.184.216.34"
PUBLIC_IP_V6 = "2606:2800:220:1:248:1893:25c8:1946"


class FakeResponse:
    def __init__(
        self,
        body=b"",
        status_code=200,
        headers=None,
        url="https://example.com/photos/sample.png",
        redirect=False,
        chunks=None,
    ):
        self.status_code = status_code
        self.headers = headers or {}
        self.url = url
        self.is_redirect = redirect
        self.is_permanent_redirect = False
        self.closed = False
        self._chunks = chunks if chunks is not None else ([body] if body else [])
        self.iterated = False

    def iter_content(self, chunk_size=1):
        self.iterated = True
        for chunk in self._chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    def close(self):
        self.closed = True


def image_response(body=PNG_BYTES, **kwargs):
    headers = {"Content-Type": "image/png"}
    headers.update(kwargs.pop("headers", {}))
    return FakeResponse(body=body, headers=headers, **kwargs)


def fake_getaddrinfo(ip):
    def _getaddrinfo(host, port, type=None, **kwargs):
        if ":" in ip:
            return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, port, 0, 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    return _getaddrinfo


class DownloaderUnitTests(unittest.TestCase):
    def test_allowed_content_types_are_raster_formats(self):
        self.assertIn("image/png", ALLOWED_CONTENT_TYPES)
        self.assertIn("image/jpeg", ALLOWED_CONTENT_TYPES)
        self.assertNotIn("image/svg+xml", ALLOWED_CONTENT_TYPES)
        self.assertNotIn("text/html", ALLOWED_CONTENT_TYPES)

    @patch("image_download_service.downloader.socket.getaddrinfo", side_effect=fake_getaddrinfo(PUBLIC_IP))
    def test_validate_url_accepts_public_hosts(self, _resolve):
        self.assertEqual(
            validate_url("  https://example.com/photo.png  "),
            "https://example.com/photo.png",
        )

    def test_validate_url_rejects_bad_inputs(self):
        bad_urls = [
            None,
            "",
            "   ",
            "ftp://example.com/a.png",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "data:image/png;base64,AAAA",
            "gopher://example.com/_x",
            "https:///no-host.png",
            "http://[::1/a.png",
            "http://example.com:99999/a.png",
            "http://example.com:0/a.png",
            "https://alex:secret@example.com/a.png",
            "https://example.com/" + "a" * 2048,
            "https://example.com/a.png\r\nX-Injected: 1",
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                with self.assertRaises(DownloadError) as ctx:
                    validate_url(url)
                self.assertEqual(ctx.exception.status_code, 400)

    @patch("image_download_service.downloader.socket.getaddrinfo", side_effect=socket.gaierror())
    def test_validate_url_rejects_unresolvable_host(self, _resolve):
        with self.assertRaises(DownloadError) as ctx:
            validate_url("https://does-not-resolve.example.com/a.png")
        self.assertEqual(ctx.exception.status_code, 400)


class ImageDownloadServiceTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app({"TESTING": True})
        self.client = self.app.test_client()
        resolver = patch(
            "image_download_service.downloader.socket.getaddrinfo",
            side_effect=fake_getaddrinfo(PUBLIC_IP),
        )
        self.resolve = resolver.start()
        self.addCleanup(resolver.stop)

    def _get(self, path, **kwargs):
        return self.client.get(path, **kwargs)

    def test_wsgi_entrypoint_exposes_flask_app(self):
        self.assertIsInstance(wsgi_app, Flask)
        self.assertTrue(self.app.testing)

    def test_index_describes_service(self):
        response = self._get("/")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["service"], "Image Download Service")
        self.assertEqual(payload["status"], "ok")
        self.assertIn("download", payload["endpoints"])

    def test_health(self):
        response = self._get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"status": "ok"})

    @patch("image_download_service.downloader.requests.get")
    def test_download_get_returns_image_bytes(self, mock_get):
        fake = image_response()
        mock_get.return_value = fake
        response = self._get("/api/download?url=https://example.com/photos/sample.png")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, PNG_BYTES)
        self.assertEqual(response.headers["Content-Type"], "image/png")
        self.assertEqual(
            response.headers["Content-Disposition"], 'attachment; filename="sample.png"'
        )
        self.assertEqual(response.headers["Content-Length"], str(len(PNG_BYTES)))
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)
        self.assertTrue(fake.closed)

        args, kwargs = mock_get.call_args
        self.assertEqual(args[0], "https://example.com/photos/sample.png")
        self.assertTrue(kwargs["stream"])
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["timeout"], (10.0, 10.0))

    @patch("image_download_service.downloader.requests.get")
    def test_download_post_json_with_custom_filename(self, mock_get):
        mock_get.return_value = image_response(url="https://example.com/photos/sample.png")
        response = self.client.post(
            "/api/download",
            json={"url": "https://example.com/photos/sample.png", "filename": "My Photo.PNG"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, PNG_BYTES)
        self.assertEqual(
            response.headers["Content-Disposition"], 'attachment; filename="My_Photo.PNG"'
        )

    @patch("image_download_service.downloader.requests.get")
    def test_download_post_form(self, mock_get):
        mock_get.return_value = image_response()
        response = self.client.post(
            "/api/download",
            data={"url": "https://example.com/photos/sample.png", "filename": "avatar"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers["Content-Disposition"], 'attachment; filename="avatar.png"'
        )

    @patch("image_download_service.downloader.requests.get")
    def test_download_returns_bytes_for_jpeg(self, mock_get):
        mock_get.return_value = FakeResponse(
            body=b"\xff\xd8\xff\xe0jpegdata",
            headers={"Content-Type": "image/jpeg; charset=binary"},
            url="https://example.com/",
        )
        response = self._get("/api/download?url=https://example.com/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Content-Type"], "image/jpeg")
        self.assertEqual(
            response.headers["Content-Disposition"], 'attachment; filename="image.jpg"'
        )

    @patch("image_download_service.downloader.requests.get")
    def test_missing_url_returns_400(self, mock_get):
        cases = [
            ("get", "/api/download", {}),
            ("get", "/api/download?filename=a.png", {}),
            ("post_json", "/api/download", {"json": {"filename": "a.png"}}),
            ("post_json", "/api/download", {"json": {"url": "   "}}),
            ("post_json", "/api/download", {"json": ["https://example.com/a.png"]}),
            ("post_json", "/api/download", {"data": "not-json", "content_type": "application/json"}),
            ("post_json", "/api/download", {"data": {"filename": "a.png"}}),
        ]
        for method, path, kwargs in cases:
            with self.subTest(method=method, kwargs=kwargs):
                if method == "get":
                    response = self._get(path)
                else:
                    response = self.client.post(path, **kwargs)
                self.assertEqual(response.status_code, 400)
                payload = response.get_json()
                self.assertEqual(payload["status"], "error")
                self.assertIn("url", payload["error"])
        mock_get.assert_not_called()

    def test_embedded_credentials_rejected(self):
        response = self._get("/api/download?url=https://alex:secret@example.com/a.png")
        self.assertEqual(response.status_code, 400)

    @patch("image_download_service.downloader.requests.get")
    def test_private_and_reserved_targets_are_blocked(self, mock_get):
        blocked = [
            "127.0.0.1",
            "10.0.0.5",
            "172.16.0.1",
            "192.168.1.10",
            "169.254.169.254",
            "100.64.0.1",
            "0.0.0.0",
            "224.0.0.1",
            "198.18.0.1",
            "::1",
            "::ffff:127.0.0.1",
            "::ffff:169.254.169.254",
            "fc00::1",
            "fe80::1",
        ]
        for ip in blocked:
            with self.subTest(ip=ip):
                with patch(
                    "image_download_service.downloader.socket.getaddrinfo",
                    side_effect=fake_getaddrinfo(ip),
                ):
                    response = self._get(f"/api/download?url=http://internal.example.com/image.png")
                self.assertEqual(response.status_code, 400)
                self.assertIn("not allowed", response.get_json()["error"])
        mock_get.assert_not_called()

    @patch("image_download_service.downloader.requests.get")
    def test_hostname_resolving_to_private_address_is_blocked(self, mock_get):
        with patch(
            "image_download_service.downloader.socket.getaddrinfo",
            side_effect=fake_getaddrinfo("10.1.2.3"),
        ):
            response = self._get("/api/download?url=https://intranet.example.com/logo.png")
        self.assertEqual(response.status_code, 400)
        mock_get.assert_not_called()

    @patch("image_download_service.downloader.requests.get")
    def test_mixed_public_and_private_records_are_blocked(self, mock_get):
        def _getaddrinfo(host, port, type=None, **kwargs):
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", port)),
            ]

        with patch(
            "image_download_service.downloader.socket.getaddrinfo", side_effect=_getaddrinfo
        ):
            response = self._get("/api/download?url=https://example.com/logo.png")
        self.assertEqual(response.status_code, 400)
        mock_get.assert_not_called()

    @patch("image_download_service.downloader.requests.get")
    def test_allows_ipv6_public_and_rejects_ipv4_mapped_private(self, mock_get):
        mock_get.return_value = image_response()
        with patch(
            "image_download_service.downloader.socket.getaddrinfo",
            side_effect=fake_getaddrinfo(PUBLIC_IP_V6),
        ):
            response = self._get("/api/download?url=https://example.com/logo.png")
        self.assertEqual(response.status_code, 200)

        mock_get.reset_mock()
        with patch(
            "image_download_service.downloader.socket.getaddrinfo",
            side_effect=fake_getaddrinfo("::ffff:192.168.0.1"),
        ):
            response = self._get("/api/download?url=https://example.com/logo.png")
        self.assertEqual(response.status_code, 400)
        mock_get.assert_not_called()

    @patch("image_download_service.downloader.requests.get")
    def test_private_hosts_allowed_only_when_configured(self, mock_get):
        mock_get.return_value = image_response()
        app = create_app({"TESTING": True, "ALLOW_PRIVATE_HOSTS": True})
        with patch(
            "image_download_service.downloader.socket.getaddrinfo",
            side_effect=fake_getaddrinfo("127.0.0.1"),
        ):
            response = app.test_client().get("/api/download?url=http://localhost:9000/sample.png")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, PNG_BYTES)

    def test_redirect_to_private_address_is_blocked(self):
        redirect = FakeResponse(
            status_code=302,
            headers={"Location": "http://127.0.0.1:8080/secret.png"},
            redirect=True,
        )

        def _getaddrinfo(host, port, type=None, **kwargs):
            ip = "127.0.0.1" if host == "127.0.0.1" else PUBLIC_IP
            return fake_getaddrinfo(ip)(host, port, type=type)

        with patch(
            "image_download_service.downloader.socket.getaddrinfo", side_effect=_getaddrinfo
        ), patch(
            "image_download_service.downloader.requests.get", return_value=redirect
        ) as mock_get:
            response = self._get("/api/download?url=https://example.com/redirect.png")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(mock_get.call_count, 1)
        self.assertTrue(redirect.closed)

    @patch("image_download_service.downloader.requests.get")
    def test_follows_public_redirect_and_uses_final_name(self, mock_get):
        redirect = FakeResponse(
            status_code=301,
            headers={"Location": "https://cdn.example.com/assets/final.webp"},
            redirect=True,
        )
        final = FakeResponse(
            body=b"RIFFxxxxWEBP",
            headers={"Content-Type": "image/webp"},
            url="https://cdn.example.com/assets/final.webp",
        )
        mock_get.side_effect = [redirect, final]
        response = self._get("/api/download?url=https://example.com/start.png")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Content-Type"], "image/webp")
        self.assertEqual(
            response.headers["Content-Disposition"], 'attachment; filename="final.webp"'
        )
        self.assertEqual(mock_get.call_count, 2)
        self.assertTrue(redirect.closed)
        self.assertTrue(final.closed)

    @patch("image_download_service.downloader.requests.get")
    def test_redirect_without_location_returns_502(self, mock_get):
        mock_get.return_value = FakeResponse(status_code=302, headers={}, redirect=True)
        response = self._get("/api/download?url=https://example.com/a.png")
        self.assertEqual(response.status_code, 502)

    @patch("image_download_service.downloader.requests.get")
    def test_too_many_redirects_returns_502(self, mock_get):
        def _redirect(*args, **kwargs):
            return FakeResponse(
                status_code=302,
                headers={"Location": "https://example.com/loop.png"},
                redirect=True,
            )

        mock_get.side_effect = _redirect
        app = create_app({"TESTING": True, "MAX_REDIRECTS": 3})
        response = app.test_client().get("/api/download?url=https://example.com/loop.png")
        self.assertEqual(response.status_code, 502)
        self.assertIn("too many redirects", response.get_json()["error"])
        self.assertEqual(mock_get.call_count, 4)

    @patch("image_download_service.downloader.requests.get")
    def test_non_image_content_types_are_rejected(self, mock_get):
        for content_type in (
            "text/html; charset=utf-8",
            "application/json",
            "image/svg+xml",
            "application/octet-stream",
            "",
        ):
            with self.subTest(content_type=content_type):
                fake = FakeResponse(
                    body=b"<html>not an image</html>",
                    headers={"Content-Type": content_type} if content_type else {},
                )
                mock_get.return_value = fake
                response = self._get("/api/download?url=https://example.com/page")
                self.assertEqual(response.status_code, 415)
                self.assertFalse(fake.iterated)
                self.assertTrue(fake.closed)

    @patch("image_download_service.downloader.requests.get")
    def test_declared_oversize_content_is_rejected(self, mock_get):
        fake = image_response(headers={"Content-Length": "999999999"})
        mock_get.return_value = fake
        app = create_app({"TESTING": True, "MAX_DOWNLOAD_BYTES": 1024})
        response = app.test_client().get("/api/download?url=https://example.com/big.png")
        self.assertEqual(response.status_code, 413)
        self.assertFalse(fake.iterated)
        self.assertTrue(fake.closed)

    @patch("image_download_service.downloader.requests.get")
    def test_streamed_oversize_content_is_rejected(self, mock_get):
        fake = image_response(body=b"", chunks=[b"a" * 6, b"b" * 5])
        mock_get.return_value = fake
        app = create_app({"TESTING": True, "MAX_DOWNLOAD_BYTES": 10})
        response = app.test_client().get("/api/download?url=https://example.com/big.png")
        self.assertEqual(response.status_code, 413)
        self.assertTrue(fake.closed)

    @patch("image_download_service.downloader.requests.get")
    def test_upstream_error_status_returns_502(self, mock_get):
        fake = FakeResponse(status_code=404, headers={"Content-Type": "text/html"}, body=b"nope")
        mock_get.return_value = fake
        response = self._get("/api/download?url=https://example.com/missing.png")
        self.assertEqual(response.status_code, 502)
        self.assertIn("HTTP 404", response.get_json()["error"])
        self.assertTrue(fake.closed)

    @patch("image_download_service.downloader.requests.get")
    def test_timeout_returns_504(self, mock_get):
        mock_get.side_effect = requests.Timeout("timed out")
        response = self._get("/api/download?url=https://example.com/slow.png")
        self.assertEqual(response.status_code, 504)

    @patch("image_download_service.downloader.requests.get")
    def test_connection_error_returns_502(self, mock_get):
        mock_get.side_effect = requests.ConnectionError("refused")
        response = self._get("/api/download?url=https://example.com/unreachable.png")
        self.assertEqual(response.status_code, 502)

    @patch("image_download_service.downloader.requests.get")
    def test_interrupted_stream_returns_502(self, mock_get):
        fake = image_response(
            body=b"",
            chunks=[b"a" * 4, requests.exceptions.ChunkedEncodingError("broken")],
        )
        mock_get.return_value = fake
        response = self._get("/api/download?url=https://example.com/broken.png")
        self.assertEqual(response.status_code, 502)
        self.assertTrue(fake.closed)

    @patch("image_download_service.downloader.requests.get")
    def test_empty_body_returns_502(self, mock_get):
        mock_get.return_value = image_response(body=b"")
        response = self._get("/api/download?url=https://example.com/empty.png")
        self.assertEqual(response.status_code, 502)

    @patch("image_download_service.downloader.requests.get")
    def test_untrusted_filenames_are_sanitized(self, mock_get):
        mock_get.return_value = image_response()
        cases = {
            "../../etc/passwd.png": "etc_passwd.png",
            "..\\..\\windows\\system32\\cmd.png": "windows_system32_cmd.png",
            "..": "sample.png",
            "...": "sample.png",
            "": "sample.png",
            "evil\r\nX-Injected: 1.png": "evil_X-Injected_1.png",
            "caf\u00e9 logo.png": "cafe_logo.png",
        }
        for requested, expected in cases.items():
            with self.subTest(requested=requested):
                response = self._get(
                    "/api/download",
                    query_string={"url": "https://example.com/photos/sample.png", "filename": requested},
                )
                self.assertEqual(response.status_code, 200)
                disposition = response.headers["Content-Disposition"]
                self.assertEqual(disposition, f'attachment; filename="{expected}"')
                self.assertNotIn("\r", disposition)
                self.assertNotIn("\n", disposition)

    @patch("image_download_service.downloader.requests.get")
    def test_encoded_url_path_is_sanitized(self, mock_get):
        mock_get.return_value = image_response()
        response = self._get(
            "/api/download",
            query_string={"url": "https://example.com/a/..%2F..%2Fevil.png"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers["Content-Disposition"], 'attachment; filename="evil.png"'
        )

        mock_get.return_value = image_response()
        response = self._get(
            "/api/download",
            query_string={"url": "https://example.com/photos/my%20photo.jpg"},
        )
        self.assertEqual(
            response.headers["Content-Disposition"], 'attachment; filename="my_photo.jpg"'
        )

    def test_build_filename_long_names_are_truncated(self):
        name = build_filename("image/png", requested_name="a" * 300 + ".png")
        self.assertLessEqual(len(name), 100)
        self.assertTrue(name.endswith(".png"))
        self.assertEqual(build_filename("image/png", url_path="/"), "image.png")

    def test_unknown_route_and_method_return_json_errors(self):
        response = self._get("/api/unknown")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["status"], "error")

        response = self.client.delete("/api/download")
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response.get_json()["status"], "error")

    def test_environment_configuration_is_parsed_safely(self):
        env = {
            "MAX_DOWNLOAD_BYTES": "2048",
            "REQUEST_TIMEOUT_SECONDS": "2.5",
            "MAX_REDIRECTS": "not-a-number",
            "ALLOW_PRIVATE_HOSTS": "true",
        }
        with patch.dict("os.environ", env, clear=False):
            app = create_app()
        self.assertEqual(app.config["MAX_DOWNLOAD_BYTES"], 2048)
        self.assertEqual(app.config["REQUEST_TIMEOUT_SECONDS"], 2.5)
        self.assertEqual(app.config["MAX_REDIRECTS"], 5)
        self.assertTrue(app.config["ALLOW_PRIVATE_HOSTS"])

        with patch.dict("os.environ", {"MAX_DOWNLOAD_BYTES": "-5", "ALLOW_PRIVATE_HOSTS": "false"}):
            app = create_app()
        self.assertEqual(app.config["MAX_DOWNLOAD_BYTES"], 4 * 1024 * 1024)
        self.assertFalse(app.config["ALLOW_PRIVATE_HOSTS"])


if __name__ == "__main__":
    unittest.main()
