"""Find the pilot's public HTTPS address and write it to /pilot/public/url.

Either PILOT_PUBLIC_URL is set (tests, or your own tunnel), or this asks the cloudflared
container for the address of its free Quick Tunnel (its metrics server answers
/quicktunnel with {"hostname": "<name>.trycloudflare.com"}). The address is not a secret.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

OUT = Path(os.environ.get("PILOT_PUBLIC_DIR", "/pilot/public")) / "url"
METRICS = os.environ.get("PILOT_TUNNEL_METRICS", "http://cloudflared:2000/quicktunnel")
TIMEOUT_SECONDS = int(os.environ.get("PILOT_TUNNEL_TIMEOUT", "180"))
_HOST = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")


def _origin(value: str) -> str:
    value = value.strip().rstrip("/")
    if not value.startswith("https://"):
        raise ValueError("the public URL must start with https://")
    host = value.removeprefix("https://")
    if not _HOST.match(host):
        raise ValueError("the public URL must be https://<host name> with no path or port")
    return value


def _from_cloudflared() -> str:
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(METRICS, timeout=5) as response:  # noqa: S310
                hostname = json.load(response).get("hostname") or ""
            if hostname:
                return _origin("https://" + hostname)
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(2)
    raise TimeoutError("cloudflared did not report a Quick Tunnel address in time")


def main() -> int:
    try:
        explicit = os.environ.get("PILOT_PUBLIC_URL", "").strip()
        url = _origin(explicit) if explicit else _from_cloudflared()
    except (ValueError, TimeoutError) as error:
        print(f"tunnel-url: {error}", file=sys.stderr)
        return 1
    tmp = OUT.with_name("url.tmp")
    tmp.write_text(url)
    tmp.replace(OUT)
    print(f"tunnel-url: public address {url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
