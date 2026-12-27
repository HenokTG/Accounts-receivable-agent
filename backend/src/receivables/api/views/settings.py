"""How far the owner trusts the agent, one kind of decision at a time."""

from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from receivables.application.decisions import AREA_NAMES
from receivables.application.owner import AgencySettings
from receivables.application.services import get_agency
from receivables.db.models import Agency, Decision, Instruction
from receivables.domain.instructions import InstructionKind
from receivables.domain.kinds import Area
from receivables.domain.rules import HIGHEST_LEVEL, SUGGESTS
from receivables.domain.trust import APPROVALS_NEEDED, PastDecision, streak


class AreaView(BaseModel):
    area: Area
    name: str
    level: int
    highest: int
    approvals: int  # in a row, without a change
    needed: int
    since: datetime | None
    ready: bool  # it has earned the right to ask for more


class SettingsView(BaseModel):
    settings: AgencySettings
    areas: list[AreaView]


class InstructionView(BaseModel):
    id: str
    text: str
    summary: str
    understood: bool
    created_at: datetime
    applied_at: datetime | None
    dismissed_at: datetime | None


def settings_view(session: Session) -> SettingsView:
    agency = get_agency(session)
    return SettingsView(
        settings=AgencySettings.model_validate(agency), areas=area_views(session, agency)
    )


def area_views(session: Session, agency: Agency) -> list[AreaView]:
    decided = session.scalars(select(Decision).where(Decision.area.is_not(None))).all()
    views: list[AreaView] = []
    for area in Area:
        past = [PastDecision(d.at, d.unchanged, d.seconds) for d in decided if d.area is area]
        now, level = streak(past), int(agency.trust.get(area, SUGGESTS))
        views.append(
            AreaView(
                area=area,
                name=AREA_NAMES[area],
                level=level,
                highest=HIGHEST_LEVEL[area],
                approvals=now.approvals,
                needed=APPROVALS_NEEDED,
                since=now.since,
                ready=now.ready and level == SUGGESTS,
            )
        )
    return views


def instruction_view(instruction: Instruction) -> InstructionView:
    return InstructionView(
        id=str(instruction.id),
        text=instruction.text,
        summary=instruction.summary,
        understood=instruction.kind is not InstructionKind.NOT_SUPPORTED,
        created_at=instruction.created_at,
        applied_at=instruction.applied_at,
        dismissed_at=instruction.dismissed_at,
    )


def recent_instructions(session: Session) -> list[InstructionView]:
    recent = select(Instruction).order_by(Instruction.created_at.desc()).limit(20)
    return [instruction_view(instruction) for instruction in session.scalars(recent)]
