"""Ingress rewriter proxy against the real Ghost (Given-When-Then).

The proxy on the ingress port rewrites HTML responses only when the
request carries a valid X-Ingress-Path header: root-relative asset
references and redirect Locations gain the ingress prefix, gzipped
responses are rewritten too, and everything else — direct traffic,
non-HTML responses, and requests with near-valid but invalid headers —
must pass through byte-identical.
"""

import gzip
import re

import harness
import pytest


def test_ingress_request_is_rewritten(booted_addon):
    # Given a booted container
    # When the blog front page is fetched through the ingress port
    # with a valid X-Ingress-Path header
    # Then root-relative asset references carry the ingress prefix
    # and Content-Length matches the rewritten body (a stale length
    # truncates or hangs the page in browsers)
    resp = booted_addon.get(harness.INGRESS_PORT, "/",
                            {"X-Ingress-Path": harness.INGRESS_PATH})
    assert harness.INGRESS_PATH.encode() in resp.body
    if "content-length" in resp.headers:
        assert int(resp.headers["content-length"]) == len(resp.body)


def test_ingress_rewrite_survives_gzip(booted_addon):
    # Given the same front page requested with Accept-Encoding: gzip
    # (browsers send it; urllib does not)
    # When the (possibly gzipped) body is decompressed
    # Then the ingress prefix is present and Content-Length matches
    resp = booted_addon.get(harness.INGRESS_PORT, "/",
                            {"X-Ingress-Path": harness.INGRESS_PATH,
                             "Accept-Encoding": "gzip"})
    body = gzip.decompress(resp.body) if resp.body[:2] == b"\x1f\x8b" else resp.body
    assert harness.INGRESS_PATH.encode() in body
    if "content-length" in resp.headers:
        assert int(resp.headers["content-length"]) == len(resp.body)


def test_redirect_location_carries_ingress_prefix(booted_addon):
    # Given a booted container (the no-redirect opener keeps the 3xx visible)
    # When /ghost is fetched through the ingress port with a valid header
    # Then the redirect Location carries the ingress prefix
    resp = booted_addon.get(harness.INGRESS_PORT, "/ghost",
                            {"X-Ingress-Path": harness.INGRESS_PATH})
    assert resp.status in (301, 302, 307, 308)
    assert harness.INGRESS_PATH in resp.headers["location"]


def test_admin_document_served_through_ingress(booted_addon):
    # Given a booted container
    # When /ghost/ is fetched through the ingress port with a valid header
    # Then it answers 200 and carries the injected admin theme marker
    # (ADMIN_SCRIPT_MARKER in ghost-ingress-proxy, verified in source)
    resp = booted_addon.get(harness.INGRESS_PORT, "/ghost/",
                            {"X-Ingress-Path": harness.INGRESS_PATH})
    assert resp.status == 200
    assert b"data-ha-admin-theme" in resp.body


def test_direct_traffic_is_byte_identical(booted_addon):
    # Given a booted container
    # When the front page is fetched twice directly and once on the ingress
    # port without the header
    # Then all three bodies are byte-identical (the direct-vs-direct pair is
    # the control proving Ghost itself is stable)
    first = booted_addon.get(harness.GHOST_PORT, "/").body
    second = booted_addon.get(harness.GHOST_PORT, "/").body
    via_proxy = booted_addon.get(harness.INGRESS_PORT, "/").body
    assert first == second == via_proxy


@pytest.mark.parametrize("target", ["asset", "json"])
def test_non_html_passes_through_unchanged(booted_addon, target):
    # Given a booted container, an asset path extracted from the front page,
    # and a JSON endpoint (both must answer 200 and pass through untouched:
    # status, content-type and body all compared)
    # When each is fetched on the ingress port with a valid header
    # Then the bytes equal the direct response
    if target == "asset":
        page = booted_addon.get(harness.GHOST_PORT, "/").body.decode()
        match = re.search(r'''(?:src|href)=["'](/assets/[^"']+|/content/[^"']+)["']''', page)
        assert match, f"no asset reference found in front page: {page[:500]}"
        path = match.group(1)
    else:
        path = "/ghost/api/admin/site/"
    direct = booted_addon.get(harness.GHOST_PORT, path)
    via_proxy = booted_addon.get(harness.INGRESS_PORT, path,
                                 {"X-Ingress-Path": harness.INGRESS_PATH})
    # two identical 404s would pass vacuously: the endpoint must actually
    # answer 200 (if /ghost/api/admin/site/ is not public in Ghost 6, that
    # is a finding — pick a verified public JSON endpoint and note it here)
    assert direct.status == 200
    assert (via_proxy.status, via_proxy.headers.get("content-type"), via_proxy.body) \
        == (direct.status, direct.headers.get("content-type"), direct.body)


@pytest.mark.parametrize("spoofed", [
    "/evil",
    "/api/hassio_ingress/",
    "/api/hassio_ingress/e2e/../x",
    '/api/hassio_ingress/ev"il',
    "/api/hassio_ingress/evil<script>",
    "/api/hassio_ingress/ev il",   # inner whitespace survives Node's header trim
    harness.INGRESS_PATH + "/",
], ids=["foreign", "empty-token", "traversal", "quote", "markup", "inner-space", "extra-slash"])
def test_spoofed_ingress_header_is_not_rewritten(booted_addon, spoofed):
    # Given a booted container
    # When the front page is fetched with a near-valid but invalid header
    # Then the body is byte-identical to direct access
    # (outer whitespace is NOT a valid spoof: Node's HTTP parser trims
    # header values, so a trailing space arrives as the valid path)
    direct = booted_addon.get(harness.GHOST_PORT, "/").body
    spoofed_body = booted_addon.get(harness.INGRESS_PORT, "/", {"X-Ingress-Path": spoofed}).body
    assert spoofed_body == direct
