"""One owner, one password, a signed cookie."""

import hmac
import secrets
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, Response, status
from itsdangerous import BadSignature, URLSafeTimedSerializer

from receivables.config import Settings

COOKIE = "session"
MAX_AGE = 7 * 24 * 3600
MOST_FAILURES, PER_SECONDS = 5, 60


class Auth:
    def __init__(self, settings: Settings) -> None:
        self._password = settings.owner_password
        self._cron = settings.cron_secret
        secret = settings.session_secret
        # Without SESSION_SECRET, signing in again after a restart is the only cost.
        key = secret.get_secret_value() if secret else secrets.token_urlsafe(32)
        self._signer = URLSafeTimedSerializer(key, salt="owner-session")
        self._secure = settings.app_url.startswith("https://")
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    @property
    def needed(self) -> bool:
        return self._password is not None

    def is_owner(self, request: Request) -> bool:
        if not self.needed:
            return True
        try:
            self._signer.loads(request.cookies.get(COOKIE, ""), max_age=MAX_AGE)
        except BadSignature:
            return False
        return True

    def sign_in(self, request: Request, response: Response, password: str) -> None:
        failures = self._failures[request.client.host if request.client else ""]
        now = time.monotonic()
        while failures and failures[0] < now - PER_SECONDS:
            failures.popleft()
        if len(failures) >= MOST_FAILURES:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Wait a minute and try again."
            )
        if self._password is None or not _same(password, self._password.get_secret_value()):
            failures.append(now)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "That password isn’t right.")
        failures.clear()
        response.set_cookie(
            COOKIE,
            self._signer.dumps("owner"),
            max_age=MAX_AGE,
            httponly=True,
            samesite="strict",
            secure=self._secure,
        )

    def is_scheduler(self, request: Request) -> bool:
        given = request.headers.get("Authorization", "").removeprefix("Bearer ")
        return self._cron is not None and _same(given, self._cron.get_secret_value())


def _same(given: str, expected: str) -> bool:
    return hmac.compare_digest(given.encode(), expected.encode())
