"""
- This module reads an image from SVG text, a data URL, base64 or an http(s) URL.
- This module checks the type of the image by its first bytes.
- A download goes only to public IP addresses, and each redirect is checked again.
"""
from __future__ import annotations

import base64
import binascii
import ipaddress
import socket
import urllib.parse
import urllib.request

MAX_BYTES = 5 * 1024 * 1024
TIMEOUT = 15


def sniff(data: bytes) -> str | None:
    """Return the MIME type of an image, or None for an unknown type."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    head = data[:2048].lstrip().lower()
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:].lstrip()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head):
        return "image/svg+xml"
    return None


def _check_host(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("adresa obrázka musí začínať http:// alebo https://")
    for info in socket.getaddrinfo(parts.hostname, parts.port or 443, proto=socket.IPPROTO_TCP):
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise ValueError(f"adresa {parts.hostname} nie je verejná")


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_host(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(url: str) -> bytes:
    _check_host(url)
    opener = urllib.request.build_opener(_CheckedRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": "SchoolCheck/2"})
    with opener.open(req, timeout=TIMEOUT) as resp:
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("obrázok je väčší ako 5 MB")
    return data


def load(source: str) -> tuple[bytes, str]:
    """Return (data, mime) of an image source. Raise ValueError for a bad source."""
    s = (source or "").strip()
    if not s:
        raise ValueError("prázdny obrázok")
    low = s[:200].lower()
    if low.startswith("<svg") or low.startswith("<?xml"):
        data = s.encode("utf-8")
    elif low.startswith("data:"):
        try:
            data = base64.b64decode(s.split(",", 1)[1], validate=False)
        except (IndexError, binascii.Error, ValueError):
            raise ValueError("chybná data URL") from None
    elif low.startswith("http://") or low.startswith("https://"):
        try:
            data = _download(s)
        except ValueError:
            raise
        except Exception as e:  # network errors and HTTP errors
            raise ValueError(f"obrázok sa nepodarilo stiahnuť: {e}") from None
    else:
        try:
            data = base64.b64decode(s, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("obrázok nie je SVG, data URL, base64 ani URL") from None
    if len(data) > MAX_BYTES:
        raise ValueError("obrázok je väčší ako 5 MB")
    mime = sniff(data)
    if not mime:
        raise ValueError("neznámy typ obrázka (povolené: PNG, JPEG, GIF, WebP, SVG)")
    return data, mime
