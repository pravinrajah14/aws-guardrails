"""Numeric-loopback HTTP without proxy inheritance or redirect following."""

import urllib.request
from urllib.parse import urlsplit, urlunsplit


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def open_local(url, data=None, timeout=150):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in ("localhost", "127.0.0.1", "::1")
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("Model traffic requires plain HTTP on numeric loopback")
    host = "[::1]" if parsed.hostname == "::1" else "127.0.0.1"
    if parsed.port:
        host += ":" + str(parsed.port)
    target = urlunsplit(("http", host, parsed.path, parsed.query, ""))
    request = urllib.request.Request(
        target,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirect()
    ).open(request, timeout=timeout)
