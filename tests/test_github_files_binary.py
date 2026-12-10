"""`github_files op='write'`: `content_base64`, `max_bytes` and `require_square`.

`source_url` itself (fetch, egress guard, 5 MB, 30 s) is covered with the other GitHub
tests (`test_github_leexi_productlane.py`). Here the network is simulated at
`requests.Session.request` only, the egress resolution at its seam
(`egress.resolved_addresses`): the real guard, the real GitHub client and its base64
encoding run. Every refusal asserts NO request left for GitHub: no commit.

The images below are REAL files (written by an image library, its size read back by it), not
bytes built from the same reading of the spec as the parser under test.
"""
from __future__ import annotations

import asyncio
import base64

import pytest
import requests

from oto_mcp import egress, file_content
from oto_mcp.mcp_errors import McpError

PNG_7x5 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAcAAAAFCAIAAAAG+GGPAAAAFElEQVR4nGM8ISfHgAGYMIWoIgoAcO4BDp5SBC0AAAAASUVORK5CYII=")
PNG_4x4 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAADElEQVR4nGNgIB0AAAA0AAF2Xq7DAAAAAElFTkSuQmCC")
JPEG_7x5_PROGRESSIVE = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERXRTc4UG1R"
    "V19iZ2hnPk1xeXBkeFxlZ2P/2wBDARESEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2Nj"
    "Y2NjY2NjY2NjY2NjY2P/wgARCAAFAAcDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAT/xAAVAQEBAAAAAAAAAAAA"
    "AAAAAAADBf/aAAwDAQACEAMQAAABjAVP/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABBQJ//8QAFBEBAAAAAAAAAAAA"
    "AAAAAAAAAP/aAAgBAwEBPwF//8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAgBAgEBPwF//8QAFBABAAAAAAAAAAAAAAAAAAAA"
    "AP/aAAgBAQAGPwJ//8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPyF//9oADAMBAAIAAwAAABAD/8QAFBEBAAAAAAAA"
    "AAAAAAAAAAAAAP/aAAgBAwEBPxB//8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAgBAgEBPxB//8QAFBABAAAAAAAAAAAAAAAA"
    "AAAAAP/aAAgBAQABPxB//9k=")
WEBP_LOSSY_7x5 = base64.b64decode(
    "UklGRjYAAABXRUJQVlA4ICoAAACQAQCdASoHAAUAAsBMJaACdLoAA5gA/u2QP4hd7G2//PTP62/j/xkAAAA=")
WEBP_LOSSLESS_7x5 = base64.b64decode("UklGRh4AAABXRUJQVlA4TBEAAAAvBgABAAdQjyLXo/+BiOh/AAA=")
WEBP_EXTENDED_6x9 = base64.b64decode(
    "UklGRkgAAABXRUJQVlA4WAoAAAAQAAAABQAACAAAQUxQSAoAAAABB1CyiAhERP8DVlA4IBgAAAAwAQCdASoGAAkAAsBMJaQAA3AA/vfggAA=")

@pytest.mark.parametrize("data,fmt,dims", [
    (PNG_7x5, "png", (7, 5)),
    (PNG_4x4, "png", (4, 4)),
    (JPEG_7x5_PROGRESSIVE, "jpeg", (7, 5)),
    (WEBP_LOSSY_7x5, "webp", (7, 5)),
    (WEBP_LOSSLESS_7x5, "webp", (7, 5)),
    (WEBP_EXTENDED_6x9, "webp", (6, 9)),
])
def test_the_header_gives_format_and_size(data, fmt, dims):
    assert file_content.image_format(data) == fmt
    assert file_content.image_dimensions(data) == dims


def test_no_size_for_what_is_not_an_image():
    assert file_content.image_dimensions(b"<html>hello</html>") is None
    assert file_content.image_dimensions(PNG_7x5[:20]) is None


def _reponse(status=200, contenu=b"", headers=None, url=""):
    r = requests.Response()
    r.status_code, r._content, r._content_consumed = status, contenu, True
    r.headers.update(headers or {})
    r.url = url
    return r


@pytest.fixture(autouse=True)
def reseau(monkeypatch):
    """`https://cdn.example.com/…` serves `reseau.fichier`; the GitHub API records the PUT."""
    monkeypatch.setattr("oto_mcp.access.resolve_credential_fields",
                        lambda provider, account=None: {"token": "t", "base_url": ""})
    monkeypatch.setattr(egress, "resolved_addresses", lambda hote, port: {"93.184.216.34"})

    class _Reseau:
        fichier = PNG_4x4
        appels = []

    def _request(self, method, url, **kw):
        _Reseau.appels.append((method, url, kw))
        if url.startswith("https://cdn.example.com/"):
            return _reponse(200, _Reseau.fichier, {"Content-Type": "image/png"}, url)
        if method == "PUT" and "/contents/" in url:
            return _reponse(201, b'{"content": {"path": "p", "sha": "blob1"}, '
                                 b'"commit": {"sha": "c1"}}',
                            {"Content-Type": "application/json"}, url)
        pytest.fail(f"unexpected request: {method} {url}")

    monkeypatch.setattr(requests.Session, "request", _request)
    return _Reseau


def _puts(reseau):
    return [kw["json"] for m, _u, kw in reseau.appels if m == "PUT"]


def _write(**kw):
    from fastmcp import FastMCP
    from oto_mcp.tools import github as gh
    m = FastMCP("t")
    gh.register(m)
    tool = {t.name: t for t in asyncio.run(m._list_tools())}["github_files"]
    args = {"op": "write", "owner": "o", "repo": "r", "message": "add logo",
            "branch": "feat/logos", **kw}
    res = asyncio.run(tool.run(args))
    return getattr(res, "structured_content", None) or res


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def test_content_base64_is_committed_as_is(reseau):
    out = _write(path="docs/a.pdf", content_base64=_b64(b"%PDF-1.4 not an image"))
    (corps,) = _puts(reseau)
    assert base64.b64decode(corps["content"]) == b"%PDF-1.4 not an image"
    assert corps["branch"] == "feat/logos"
    assert out["source"] == {"bytes": len(b"%PDF-1.4 not an image")}
    assert out["commit"] == {"sha": "c1"}


def test_invalid_base64_is_refused(reseau):
    with pytest.raises(McpError, match="not valid base64"):
        _write(path="x.png", content_base64="%%%not base64%%%")
    assert reseau.appels == []


def test_require_square_adds_the_image_to_the_source(reseau):
    out = _write(path="public/logos/x.png", source_url="https://cdn.example.com/x.png",
                 require_square=True)
    (corps,) = _puts(reseau)
    assert base64.b64decode(corps["content"]) == PNG_4x4
    assert out["source"] == {"bytes": len(PNG_4x4), "content_type": "image/png",
                             "type": "png", "width": 4, "height": 4}


def test_without_require_square_any_bytes_are_committed(reseau):
    reseau.fichier = PNG_7x5
    _write(path="hero.png", source_url="https://cdn.example.com/hero.png")
    assert len(_puts(reseau)) == 1


def test_non_square_is_refused_when_required(reseau):
    reseau.fichier = PNG_7x5
    with pytest.raises(McpError, match="7x5"):
        _write(path="x.png", source_url="https://cdn.example.com/x.png", require_square=True)
    assert _puts(reseau) == []


@pytest.mark.parametrize("contenu", [b"<!doctype html><title>Not found</title>",
                                     b'<svg xmlns="http://www.w3.org/2000/svg"/>'])
def test_require_square_refuses_what_is_not_an_image(reseau, contenu):
    reseau.fichier = contenu
    with pytest.raises(McpError, match="not a png, jpeg or webp"):
        _write(path="x.png", source_url="https://cdn.example.com/x.png", require_square=True)
    assert _puts(reseau) == []


def test_require_square_refuses_an_extension_that_lies(reseau):
    with pytest.raises(McpError, match="matching extension"):
        _write(path="x.jpg", content_base64=_b64(PNG_4x4), require_square=True)
    assert reseau.appels == []


def test_max_bytes_lowers_the_cap(reseau):
    with pytest.raises(McpError, match="over the cap of 50 "):
        _write(path="x.png", source_url="https://cdn.example.com/x.png", max_bytes=50)
    with pytest.raises(McpError, match="more than 50 bytes"):
        _write(path="x.png", content_base64=_b64(PNG_7x5), max_bytes=50)
    assert _puts(reseau) == []
    _write(path="x.png", content_base64=_b64(PNG_4x4), max_bytes=len(PNG_4x4))
    assert len(_puts(reseau)) == 1


def test_max_bytes_cannot_raise_the_ceiling(reseau):
    from oto_mcp.tools import github as G
    trop = b"\0" * (G.SOURCE_URL_MAX_BYTES + 1)
    with pytest.raises(McpError, match=f"over the cap of {G.SOURCE_URL_MAX_BYTES} "):
        _write(path="x.bin", content_base64=_b64(trop), max_bytes=10 ** 9)
    assert reseau.appels == []


@pytest.mark.parametrize("max_bytes", [0, -1])
def test_max_bytes_must_be_positive(reseau, max_bytes):
    with pytest.raises(McpError, match="positive integer"):
        _write(path="x.png", content_base64=_b64(PNG_4x4), max_bytes=max_bytes)
    assert reseau.appels == []


@pytest.mark.parametrize("kw", [{}, {"content": "x", "content_base64": "AA=="},
                                {"content_base64": "AA==",
                                 "source_url": "https://cdn.example.com/x"}])
def test_exactly_one_content_source(reseau, kw):
    with pytest.raises(McpError, match="exactly one of `content`"):
        _write(path="x.png", **kw)
    assert reseau.appels == []
