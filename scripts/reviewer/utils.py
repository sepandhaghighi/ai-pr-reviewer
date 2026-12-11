from __future__ import annotations

import urllib.error
import urllib.request


class ReviewerError(Exception):
    """Raised on invalid configuration, network errors, or API failures."""


def http_request(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | str | None = None,
    timeout: int = 60,
) -> tuple[int, str]:
    data = body.encode("utf-8") if isinstance(body, str) else body
    req = urllib.request.Request(
        url=url,
        data=data,
        headers=headers or {},
        method=method,
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise ReviewerError(f"HTTP {exc.code} from {url}: {err_body[:500]}") from exc
    except urllib.error.URLError as exc:
        raise ReviewerError(f"Network error for {url}: {exc.reason}") from exc