
from __future__ import annotations
import requests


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

    try:
        response = requests.request(
            method=method,
            url=url,
            headers=headers or {},
            data=data,
            timeout=timeout,
        )

        response.raise_for_status()

        return (
            response.status_code,
            response.content.decode("utf-8", errors="replace"),
        )

    except requests.HTTPError as exc:
        response = exc.response
        status_code = response.status_code if response is not None else "unknown"
        err_body = response.text if response is not None else ""

        raise ReviewerError(
            f"HTTP {status_code} from {url}: {err_body[:500]}"
        ) from exc

    except requests.RequestException as exc:
        raise ReviewerError(
            f"Network error for {url}: {exc}"
        ) from exc
