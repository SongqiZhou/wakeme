"""Fetcher base classes: bounded, timeout-enforced async HTTP."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Mapping

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ..models import SourceType
from ..utils import utcnow

__all__ = [
    "DEFAULT_TIMEOUT",
    "MAX_RESPONSE_BYTES",
    "DEFAULT_USER_AGENT",
    "FetchError",
    "ResponseTooLargeError",
    "FetchResult",
    "HttpPayload",
    "BaseFetcher",
]

DEFAULT_TIMEOUT = 15.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
DEFAULT_USER_AGENT = (
    "Watchhound/0.1 (+https://github.com/watchhound/watchhound; local-first web intelligence agent)"
)


class FetchError(RuntimeError):
    """Any failure to retrieve a target (network, HTTP status, parse, size)."""

    def __init__(self, message: str, *, url: str = "", status_code: int | None = None) -> None:
        super().__init__(message)
        self.url = url
        self.status_code = status_code


class ResponseTooLargeError(FetchError):
    pass


class FetchResult(BaseModel):
    """Normalized output of every fetcher."""

    model_config = ConfigDict(extra="ignore")

    url: str
    title: str = ""
    raw_text: str = ""
    items: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    status_code: int = 200
    fetched_at: datetime = Field(default_factory=utcnow)
    source_type: SourceType = SourceType.WEB


@dataclass
class HttpPayload:
    url: str
    status_code: int
    content: bytes
    headers: Mapping[str, str] = field(default_factory=dict)
    encoding: str | None = None

    @property
    def content_type(self) -> str:
        return str(self.headers.get("content-type", "")).lower()

    def text(self) -> str:
        for enc in (self.encoding, "utf-8"):
            if not enc:
                continue
            try:
                return self.content.decode(enc)
            except (LookupError, UnicodeDecodeError):
                continue
        return self.content.decode("utf-8", errors="replace")


class BaseFetcher(ABC):
    """Common plumbing: UA, headers, 15s total timeout, 2 MB streaming cap.

    Pass ``client`` (e.g. one built on ``httpx.MockTransport``) to share a connection
    pool or to test without network access.
    """

    source_type: ClassVar[SourceType] = SourceType.WEB

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        max_bytes: int = MAX_RESPONSE_BYTES,
        user_agent: str = DEFAULT_USER_AGENT,
        headers: Mapping[str, str] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.timeout = float(timeout)
        self.max_bytes = int(max_bytes)
        self.user_agent = user_agent
        self.headers = dict(headers or {})
        self._client = client

    @abstractmethod
    async def fetch(self, url: str) -> FetchResult:
        """Fetch ``url`` and return a normalized :class:`FetchResult`."""

    # ------------------------------------------------------------------ http
    def _build_headers(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.5",
            "Accept-Language": "en-US,en;q=0.8,zh-CN;q=0.6",
        }
        headers.update(extra or {})
        headers.update(self.headers)
        return headers

    async def _stream(
        self,
        client: httpx.AsyncClient,
        url: str,
        headers: Mapping[str, str],
        params: Mapping[str, Any] | None,
    ) -> HttpPayload:
        async with client.stream(
            "GET", url, headers=headers, params=params, follow_redirects=True
        ) as response:
            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > self.max_bytes:
                raise ResponseTooLargeError(
                    f"Response too large: {int(declared):,} bytes > {self.max_bytes:,} cap",
                    url=url,
                    status_code=response.status_code,
                )
            buf = bytearray()
            async for chunk in response.aiter_bytes():
                buf.extend(chunk)
                if len(buf) > self.max_bytes:
                    raise ResponseTooLargeError(
                        f"Response exceeded {self.max_bytes:,} byte cap", url=url,
                        status_code=response.status_code,
                    )
            if response.status_code >= 400:
                raise FetchError(
                    f"HTTP {response.status_code} {response.reason_phrase} for {url}",
                    url=url,
                    status_code=response.status_code,
                )
            return HttpPayload(
                url=str(response.url),
                status_code=response.status_code,
                content=bytes(buf),
                headers=dict(response.headers),
                encoding=response.charset_encoding,
            )

    async def http_get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> HttpPayload:
        """GET with a hard total timeout and a streaming size cap."""
        merged = self._build_headers(headers)
        try:
            if self._client is not None:
                return await asyncio.wait_for(
                    self._stream(self._client, url, merged, params), timeout=self.timeout
                )
            async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout)) as client:
                return await asyncio.wait_for(
                    self._stream(client, url, merged, params), timeout=self.timeout
                )
        except FetchError:
            raise
        except (asyncio.TimeoutError, httpx.TimeoutException) as exc:
            raise FetchError(f"Timed out after {self.timeout:.0f}s fetching {url}", url=url) from exc
        except httpx.HTTPError as exc:
            raise FetchError(f"{type(exc).__name__}: {exc} ({url})", url=url) from exc

    async def get_json(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> Any:
        import json

        payload = await self.http_get(
            url, headers={"Accept": "application/json", **(headers or {})}, params=params
        )
        try:
            return json.loads(payload.text())
        except ValueError as exc:
            raise FetchError(f"Invalid JSON from {url}: {exc}", url=url) from exc
