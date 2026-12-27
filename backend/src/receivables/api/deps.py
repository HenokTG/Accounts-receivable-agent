"""What every route needs: the services, the sign-in check, and somewhere to go on with the work."""

from time import monotonic
from typing import Annotated
from uuid import UUID

from fastapi import BackgroundTasks, Depends, HTTPException, Request, status

from receivables.api.auth import Auth
from receivables.application.runs import carry_on
from receivables.application.services import Services

NO_CONTENT = status.HTTP_204_NO_CONTENT


class Presence:
    """When the owner's app last asked for something. Somebody who is watching sees news sooner."""

    def __init__(self) -> None:
        self._last = float("-inf")

    def seen(self) -> None:
        self._last = monotonic()

    def is_here(self, within_seconds: float) -> bool:
        return monotonic() - self._last < within_seconds


def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


def get_auth(request: Request) -> Auth:
    auth: Auth = request.app.state.auth
    return auth


Use = Annotated[Services, Depends(get_services)]
Guard = Annotated[Auth, Depends(get_auth)]


def only_owner(request: Request, auth: Guard) -> None:
    if not auth.is_owner(request):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Please sign in.")
    presence: Presence = request.app.state.presence
    presence.seen()


class Afterwards:
    """The answer goes back at once. What follows from it is done right after that, and if the
    process dies, the next run does it."""

    def __init__(self, background: BackgroundTasks, services: Use) -> None:
        self._background = background
        self._services = services

    def carry_on(self, *customer_ids: UUID) -> None:
        self._background.add_task(carry_on, self._services, *customer_ids)


Then = Annotated[Afterwards, Depends()]
