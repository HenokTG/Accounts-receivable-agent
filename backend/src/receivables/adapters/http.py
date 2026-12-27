"""One way to call a JSON API: try again when that may help, and say clearly when it won't."""

from collections.abc import Callable, Mapping
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from receivables.application.ports import ServiceRefused, ServiceUnavailable

_TIMEOUT = 15
_TRIES = 3


class _Busy(ServiceUnavailable):
    def __init__(self, why: str, wait: float | None) -> None:
        super().__init__(why)
        self.wait = wait


class JsonApi:
    def __init__(
        self,
        service: str,
        base_url: str,
        headers: Mapping[str, str],
        *,
        transport: httpx.BaseTransport | None = None,
        longest_wait: float = 4,
        explain: Callable[[httpx.Response], str | None] = lambda _: None,
    ) -> None:
        self._service = service
        self._http = httpx.Client(
            base_url=base_url, headers=headers, timeout=_TIMEOUT, transport=transport
        )
        self._longest_wait = longest_wait
        self._explain = explain

    def ask(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        json: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        attempts = Retrying(
            stop=stop_after_attempt(_TRIES),
            wait=self._wait,
            retry=retry_if_exception_type(ServiceUnavailable),
            reraise=True,
        )
        return attempts(self._once, method, path, params=params, json=json, headers=headers)

    def _wait(self, state: RetryCallState) -> float:
        """As long as the service asks for, if that's not too long to keep somebody waiting."""
        problem = state.outcome.exception() if state.outcome else None
        asked = problem.wait if isinstance(problem, _Busy) else None
        usual = wait_exponential_jitter(initial=0.5, max=self._longest_wait)(state)
        return usual if asked is None else min(asked, self._longest_wait)

    def _once(self, method: str, path: str, **request: Any) -> httpx.Response:
        try:
            answer = self._http.request(method, path, **request)
        except httpx.HTTPError as error:
            raise ServiceUnavailable(
                f"{self._service} is not answering ({type(error).__name__})"
            ) from error
        if answer.status_code == 429 or answer.status_code >= 500:
            wait = answer.headers.get("Retry-After", "")
            raise _Busy(
                f"{self._service} is busy (HTTP {answer.status_code})",
                float(wait) if wait.isdigit() else None,
            )
        if answer.is_error:
            why = self._explain(answer)
            raise ServiceRefused(why or f"{self._service} refused (HTTP {answer.status_code})")
        return answer

    def read[T: BaseModel](self, shape: type[T], answer: httpx.Response) -> T:
        try:
            return shape.model_validate_json(answer.content)
        except ValidationError as error:
            raise ServiceUnavailable(f"{self._service} sent an answer I couldn’t read") from error
