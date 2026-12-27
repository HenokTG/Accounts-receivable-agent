"""The owner's screens."""

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Request, UploadFile
from pydantic import BaseModel, Field

from receivables.api.deps import NO_CONTENT, Then, Use, only_owner
from receivables.api.views.cases import CaseDetail, CaseSummary, case_detail, case_list
from receivables.api.views.customers import (
    CustomerDetail,
    CustomerSummary,
    customer_detail,
    customer_list,
)
from receivables.api.views.settings import (
    InstructionView,
    SettingsView,
    instruction_view,
    recent_instructions,
    settings_view,
)
from receivables.api.views.today import TodayView, today_view
from receivables.application.decisions import Answer, decide
from receivables.application.goals import approve_goal, end_goal, set_goal
from receivables.application.owner import (
    AgencySettings,
    confirm_instruction,
    mark_seen,
    propose_instruction,
    update_settings,
)
from receivables.application.runs import run_agent
from receivables.application.scopes import LARGEST_FILE, add_scope
from receivables.application.services import get_agency, local_day
from receivables.db.models import Instruction
from receivables.domain.kinds import Choice

router = APIRouter(prefix="/api", dependencies=[Depends(only_owner)])


# Today


@router.get("/today")
def read_today(request: Request, services: Use) -> TodayView:
    now = services.now()
    with services.sessions() as session:
        return today_view(services, session, now, request.app.state.shift)


@router.post("/today/seen", status_code=NO_CONTENT)
def today_seen(services: Use) -> None:
    mark_seen(services)


class NewGoal(BaseModel):
    cents: int = Field(gt=0, le=1_000_000_000)
    needed_on: date


@router.post("/goals", status_code=NO_CONTENT)
def create_goal(body: NewGoal, services: Use) -> None:
    set_goal(services, body.cents, body.needed_on)


@router.post("/goals/{goal_id}/approve", status_code=NO_CONTENT)
def approve_plan(goal_id: UUID, services: Use, then: Then) -> None:
    then.carry_on(*approve_goal(services, goal_id))


@router.delete("/goals/{goal_id}", status_code=NO_CONTENT)
def drop_goal(goal_id: UUID, services: Use) -> None:
    end_goal(services, goal_id)


# Cases


class DecisionBody(BaseModel):
    version: int = Field(description="Of the case the owner was looking at")
    choice: Choice
    text: str = Field(default="", max_length=10_000)
    cents: int | None = Field(default=None, gt=0, le=1_000_000_000)
    day: date | None = None
    invoice_ids: list[UUID] = Field(default_factory=list, max_length=50)
    seconds: float = Field(default=0, ge=0)


@router.get("/cases")
def list_cases(services: Use) -> list[CaseSummary]:
    now = services.now()
    with services.sessions() as session:
        return case_list(session, local_day(get_agency(session), now))


@router.get("/cases/{case_id}")
def read_case(case_id: UUID, services: Use) -> CaseDetail:
    now = services.now()
    with services.sessions() as session:
        return case_detail(session, case_id, now)


@router.post("/cases/{case_id}/decisions", status_code=NO_CONTENT)
def decide_case(case_id: UUID, body: DecisionBody, services: Use, then: Then) -> None:
    answer = Answer(
        version=body.version,
        choice=body.choice,
        text=body.text,
        cents=body.cents,
        day=body.day,
        invoice_ids=tuple(body.invoice_ids),
        seconds=body.seconds,
    )
    then.carry_on(decide(services, case_id, answer))


# Customers


@router.get("/customers")
def list_customers(services: Use) -> list[CustomerSummary]:
    now = services.now()
    with services.sessions() as session:
        return customer_list(session, now)


@router.get("/customers/{customer_id}")
def read_customer(customer_id: UUID, services: Use) -> CustomerDetail:
    now = services.now()
    with services.sessions() as session:
        return customer_detail(session, customer_id, now)


class Clauses(BaseModel):
    clauses: int


@router.post("/customers/{customer_id}/scopes")
def upload_scope(customer_id: UUID, file: UploadFile, services: Use) -> Clauses:
    """A signed scope, as PDF or plain text. Disputes are checked against its clauses."""
    content = file.file.read(LARGEST_FILE + 1)
    count = add_scope(services, customer_id, file.filename or "Signed scope", content)
    return Clauses(clauses=count)


# Instructions and settings


class Wish(BaseModel):
    text: str = Field(min_length=3, max_length=500)


class Confirmation(BaseModel):
    apply: bool


@router.get("/instructions")
def list_instructions(services: Use) -> list[InstructionView]:
    with services.sessions() as session:
        return recent_instructions(session)


@router.post("/instructions")
def propose(body: Wish, services: Use) -> InstructionView:
    instruction_id = propose_instruction(services, body.text.strip())
    with services.sessions() as session:
        return instruction_view(session.get_one(Instruction, instruction_id))


@router.post("/instructions/{instruction_id}/confirm", status_code=NO_CONTENT)
def confirm(instruction_id: UUID, body: Confirmation, services: Use, then: Then) -> None:
    then.carry_on(*confirm_instruction(services, instruction_id, apply=body.apply))


@router.get("/settings")
def read_settings(services: Use) -> SettingsView:
    with services.sessions() as session:
        return settings_view(session)


@router.put("/settings", status_code=NO_CONTENT)
def change_settings(body: AgencySettings, services: Use, then: Then) -> None:
    then.carry_on(*update_settings(services, body))


# Running the agent


class RunReport(BaseModel):
    counts: dict[str, int]
    problems: list[str]


@router.post("/runs")
def run_now(services: Use) -> RunReport:
    report = run_agent(services, "owner")
    return RunReport(counts=report.counts, problems=report.problems)
