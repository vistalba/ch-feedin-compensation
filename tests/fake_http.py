"""Minimal stand-in for aiohttp.ClientSession.get used by the clients."""

from __future__ import annotations

import json as jsonlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Self, cast

import aiohttp


@dataclass
class FakeResponse:
    status: int = 200
    body: bytes | str = b""
    headers: Mapping[str, str] = field(default_factory=dict)
    exception: BaseException | None = None

    @property
    def raw(self) -> bytes:
        return self.body.encode() if isinstance(self.body, str) else self.body

    async def read(self) -> bytes:
        return self.raw

    async def text(self) -> str:
        return self.raw.decode()

    async def json(self, content_type: str | None = None) -> Any:
        return jsonlib.loads(self.raw.decode())

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None


@dataclass
class Call:
    url: str
    params: Mapping[str, Any] | None
    headers: Mapping[str, str] | None


class FakeSession:
    """Queue responses per URL pattern; the last one of a pattern repeats."""

    def __init__(self) -> None:
        self._routes: list[tuple[re.Pattern[str], list[FakeResponse]]] = []
        self.calls: list[Call] = []

    def add(self, pattern: str, response: FakeResponse) -> None:
        for regex, queue in self._routes:
            if regex.pattern == pattern:
                queue.append(response)
                return
        self._routes.append((re.compile(pattern), [response]))

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: Any = None,
    ) -> FakeResponse:
        self.calls.append(Call(url, params, headers))
        for regex, queue in self._routes:
            if regex.search(url):
                response = queue.pop(0) if len(queue) > 1 else queue[0]
                if response.exception is not None:
                    raise response.exception
                return response
        raise AssertionError(f"Unexpected request {url}")

    def as_session(self) -> aiohttp.ClientSession:
        return cast(aiohttp.ClientSession, self)
