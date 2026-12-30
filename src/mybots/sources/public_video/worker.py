"""Entry point for a single anonymous, source-bound yt-dlp subprocess."""

from __future__ import annotations

import ipaddress
import runpy
import sys
from pathlib import Path
from typing import cast

from mybots.sources.public_video.catalog import MAX_ITEMS, SITES, Site, parse_url


def guard(site: Site, event: str, args: tuple[object, ...]) -> None:
    """Apply the site's network policy on redirects and fragment requests as well."""
    if event in {"socket.getaddrinfo", "http.client.connect"}:
        start = 0 if event == "socket.getaddrinfo" else 1
        host, port = args[start : start + 2]
        if isinstance(host, bytes):
            host = host.decode("ascii")
        if not isinstance(host, str) or not site.allows_network_host(host) or port != 443:
            raise PermissionError("Unexpected public media destination")
    elif event == "socket.connect":
        # Validate the actual address used by the socket, even after a DNS change.
        address = args[1]
        if not isinstance(address, tuple):
            raise PermissionError("Unexpected media transport")
        ip, port = cast(tuple[object, ...], address)[:2]
        endpoint = ipaddress.ip_address(str(ip))
        if port != 443 or not endpoint.is_global or endpoint.is_multicast:
            raise PermissionError("Unexpected media network")
    elif event == "subprocess.Popen":
        # Native downloaders run in this process. FFmpeg can only post-process local files.
        program = Path(str(args[0])).stem.lower()
        command = cast(list[str], args[1])
        if program not in {"ffmpeg", "ffprobe"} or any("://" in arg for arg in command):
            raise PermissionError("External media downloads are disabled")


def main() -> None:
    key = sys.argv.pop(1)
    target = parse_url(sys.argv[-1])
    site = SITES[key]
    if not site.extractors or key != target.key or target.short or target.url != sys.argv[-1]:
        raise ValueError("Expected a canonical public post URL")
    options = [
        "--use-extractors",
        site.extractors,
        "--no-update",
        "--no-plugin-dirs",
        "--no-remote-components",
        "--proxy",
        "",
        "--downloader",
        "native",
        "--socket-timeout",
        "15",
        "--extractor-retries",
        "0",
        "--retries",
        "0",
        "--fragment-retries",
        "0",
        "--abort-on-unavailable-fragments",
    ]
    if "--dump-single-json" in sys.argv:
        options += ["--playlist-end", str(MAX_ITEMS + 1)]
    sys.argv[1:1] = options
    sys.addaudithook(lambda event, args: guard(site, event, args))
    runpy.run_module("yt_dlp", run_name="__main__")


if __name__ == "__main__":
    main()
