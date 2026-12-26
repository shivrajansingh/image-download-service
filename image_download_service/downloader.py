import ipaddress
import socket
import time
from dataclasses import dataclass
from urllib.parse import unquote, urljoin, urlparse

import requests
from werkzeug.utils import secure_filename

ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_CONTENT_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/bmp": "bmp",
    "image/tiff": "tif",
    "image/avif": "avif",
    "image/x-icon": "ico",
    "image/vnd.microsoft.icon": "ico",
}

CHUNK_SIZE = 64 * 1024
MAX_URL_LENGTH = 2048
MAX_FILENAME_LENGTH = 100
MIN_TOTAL_TIMEOUT_FACTOR = 3
USER_AGENT = "ImageDownloadService/2.0"


class DownloadError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class ImageResult:
    data: bytes
    content_type: str
    filename: str


def _is_public_address(address):
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast


def _resolve_host(host, port):
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise DownloadError("Could not resolve the host in the provided URL.")

    addresses = []
    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]
        try:
            addresses.append(ipaddress.ip_address(raw))
        except ValueError:
            continue
    if not addresses:
        raise DownloadError("The host in the provided URL did not resolve to a valid address.")
    return addresses


def validate_url(url, allow_private_hosts=False):
    if not isinstance(url, str) or not url.strip():
        raise DownloadError("The 'url' parameter is required.")
    url = url.strip()
    if len(url) > MAX_URL_LENGTH:
        raise DownloadError("The 'url' parameter is too long.")
    if any(char in url for char in ("\r", "\n", "\x00")):
        raise DownloadError("The 'url' parameter contains invalid characters.")

    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        raise DownloadError("The 'url' parameter is not a valid URL.")

    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise DownloadError("Only http and https URLs are supported.")
    if not parsed.hostname:
        raise DownloadError("The URL must include a hostname.")
    if parsed.username is not None or parsed.password is not None:
        raise DownloadError("URLs with embedded credentials are not supported.")
    if port is not None and port == 0:
        raise DownloadError("The URL contains an invalid port.")

    if not allow_private_hosts:
        resolved_port = port or (443 if scheme == "https" else 80)
        for address in _resolve_host(parsed.hostname, resolved_port):
            if not _is_public_address(address):
                raise DownloadError(
                    "The URL resolves to a private, loopback or reserved network address, which is not allowed."
                )
    return url


def _fetch(url, *, timeout, allow_private_hosts, max_redirects):
    current_url = validate_url(url, allow_private_hosts=allow_private_hosts)
    for _ in range(max_redirects + 1):
        try:
            response = requests.get(
                current_url,
                stream=True,
                allow_redirects=False,
                timeout=(timeout, timeout),
                headers={"User-Agent": USER_AGENT, "Accept": "image/*;q=0.9, */*;q=0.1"},
            )
        except requests.Timeout:
            raise DownloadError("The remote server took too long to respond.", 504)
        except requests.RequestException:
            raise DownloadError("Could not reach the remote server.", 502)

        if response.is_redirect or response.is_permanent_redirect:
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise DownloadError("The remote server returned a redirect without a target.", 502)
            try:
                current_url = urljoin(current_url, location)
            except ValueError:
                raise DownloadError("The remote server returned an invalid redirect.", 502)
            current_url = validate_url(current_url, allow_private_hosts=allow_private_hosts)
            continue
        return response, current_url
    raise DownloadError("The remote server returned too many redirects.", 502)


def _read_limited(response, max_bytes, timeout):
    deadline = time.monotonic() + timeout * MIN_TOTAL_TIMEOUT_FACTOR
    chunks = []
    total = 0
    try:
        for chunk in response.iter_content(CHUNK_SIZE):
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise DownloadError(
                    f"The image exceeds the maximum allowed size of {max_bytes} bytes.", 413
                )
            if time.monotonic() > deadline:
                raise DownloadError("The image download took too long to complete.", 504)
            chunks.append(chunk)
    except DownloadError:
        raise
    except requests.RequestException:
        raise DownloadError("The connection was interrupted while downloading the image.", 502)
    if total == 0:
        raise DownloadError("The remote server returned an empty response.", 502)
    return b"".join(chunks)


def build_filename(content_type, url_path="", requested_name=None):
    extension = ALLOWED_CONTENT_TYPES.get(content_type, "img")
    candidates = []
    if isinstance(requested_name, str) and requested_name.strip():
        candidates.append(requested_name.strip())
    if url_path:
        candidates.append(unquote(url_path.rstrip("/").rsplit("/", 1)[-1]))

    cleaned = ""
    for candidate in candidates:
        cleaned = secure_filename(candidate).strip("._")
        if cleaned:
            break
    if not cleaned:
        return f"image.{extension}"

    if len(cleaned) > MAX_FILENAME_LENGTH:
        stem, dot, suffix = cleaned.rpartition(".")
        if dot and stem:
            cleaned = f"{stem[: MAX_FILENAME_LENGTH - len(suffix) - 1]}.{suffix[:16]}"
        else:
            cleaned = cleaned[:MAX_FILENAME_LENGTH]
    if "." not in cleaned:
        cleaned = f"{cleaned}.{extension}"
    return cleaned


def download_image(
    url,
    *,
    filename=None,
    max_bytes,
    timeout,
    max_redirects=5,
    allow_private_hosts=False,
):
    response, final_url = _fetch(
        url,
        timeout=timeout,
        allow_private_hosts=allow_private_hosts,
        max_redirects=max_redirects,
    )
    try:
        if response.status_code != 200:
            raise DownloadError(
                f"The remote server responded with HTTP {response.status_code}.", 502
            )
        content_type = (response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type not in ALLOWED_CONTENT_TYPES:
            raise DownloadError(
                "The URL did not return a supported image type "
                "(allowed: JPEG, PNG, GIF, WebP, BMP, TIFF, AVIF, ICO).",
                415,
            )
        declared_length = response.headers.get("Content-Length")
        if declared_length:
            try:
                if int(declared_length) > max_bytes:
                    raise DownloadError(
                        f"The image exceeds the maximum allowed size of {max_bytes} bytes.", 413
                    )
            except ValueError:
                pass
        data = _read_limited(response, max_bytes, timeout)
    finally:
        response.close()

    safe_name = build_filename(
        content_type,
        url_path=urlparse(final_url).path,
        requested_name=filename,
    )
    return ImageResult(data=data, content_type=content_type, filename=safe_name)
