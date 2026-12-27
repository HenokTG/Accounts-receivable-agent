"""What works without the owner's password: signing in, the customers' own pages, and calls from
Stripe and an outside scheduler, which prove who they are in their own way."""

from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from receivables.adapters.stand_ins import StandInBilling
from receivables.api.auth import COOKIE
from receivables.api.deps import NO_CONTENT, Guard, Then, Use
from receivables.api.routes.owner import RunReport
from receivables.api.views.pages import (
    PaymentView,
    PlanPageView,
    SessionView,
    payment_page,
    plan_page,
)
from receivables.application.decisions import accept_plan
from receivables.application.intake import take_alert
from receivables.application.ports import ServiceRefused
from receivables.application.runs import run_agent
from receivables.application.services import NotFound, Services, get_agency

router = APIRouter(prefix="/api")


class SignIn(BaseModel):
    password: str = Field(max_length=200)


@router.get("/session")
def read_session(request: Request, services: Use, auth: Guard) -> SessionView:
    with services.sessions() as session:
        agency = get_agency(session)
        parts = {
            "Stripe": services.billing.name,
            "AgentMail": services.mailbox.name,
            "Harvest": services.time_log.name,
            "Gemini": services.model.name,
        }
        return SessionView(
            signed_in=auth.is_owner(request),
            login_needed=auth.needed,
            agency_name=agency.name,
            stand_ins=[name for name, used in parts.items() if used != name.lower()],
            now=services.real_now() + timedelta(seconds=agency.clock_ahead_seconds),
            clock_moved=agency.clock_ahead_seconds != 0,
            timezone=agency.timezone,
        )


@router.post("/session", status_code=NO_CONTENT)
def sign_in(body: SignIn, request: Request, response: Response, auth: Guard) -> None:
    auth.sign_in(request, response, body.password)


@router.delete("/session", status_code=NO_CONTENT)
def sign_out(response: Response) -> None:
    response.delete_cookie(COOKIE)


# A customer's payment plan. The address can't be guessed, and it shows only this plan.


class Acceptance(BaseModel):
    offer_number: int = Field(ge=1)


@router.get("/plans/{token}")
def read_plan(token: str, services: Use) -> PlanPageView:
    now = services.now()
    with services.sessions() as session:
        return plan_page(session, token, now)


@router.post("/plans/{token}/accept", status_code=NO_CONTENT)
def agree_to_plan(token: str, body: Acceptance, services: Use, then: Then) -> None:
    then.carry_on(accept_plan(services, token, body.offer_number))


# The pretend payment page. With a real Stripe key, customers use Stripe's own page.


def _pretend_stripe(services: Services) -> StandInBilling:
    if not isinstance(services.billing, StandInBilling):
        raise NotFound
    return services.billing


@router.get("/pay/{external_id}")
def read_payment(external_id: str, services: Use) -> PaymentView:
    invoice = _pretend_stripe(services).invoice(external_id)
    with services.sessions() as session:
        return payment_page(session, invoice)


@router.post("/pay/{external_id}", status_code=NO_CONTENT)
def pay(external_id: str, services: Use, then: Then) -> None:
    customer_id = take_alert(services, _pretend_stripe(services).pay_by_card(external_id))
    if customer_id:
        then.carry_on(customer_id)


# Machines


@router.post("/cron/run")
def run_from_scheduler(request: Request, services: Use, auth: Guard) -> RunReport:
    """For an outside scheduler, which sends CRON_SECRET as a bearer token."""
    if not auth.is_scheduler(request):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong or missing token.")
    report = run_agent(services, "schedule")
    return RunReport(counts=report.counts, problems=report.problems)


@router.post("/webhooks/stripe")
async def stripe_alert(request: Request, services: Use, then: Then) -> dict[str, bool]:
    """Stripe calls this when an invoice changes. Only messages it signed are accepted."""
    payload = await request.body()
    try:
        alert = services.billing.read_alert(payload, request.headers.get("Stripe-Signature", ""))
    except ServiceRefused as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from error
    customer_id = await run_in_threadpool(take_alert, services, alert)
    if customer_id:
        then.carry_on(customer_id)
    return {"new": customer_id is not None}
