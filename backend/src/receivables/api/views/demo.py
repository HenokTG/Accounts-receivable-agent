"""The demo's own controls: what the made-up customers do next, and their side of the emails."""

from datetime import date, datetime, timedelta
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from receivables.application.demo import WEEK, Scene, Writes
from receivables.application.services import get_agency
from receivables.db.models import Customer, Message
from receivables.domain.kinds import Direction


class LineToWrite(BaseModel):
    """What to answer from a real inbox, since nobody pretends to be the customer there."""

    customer_name: str
    text: str


class SceneView(BaseModel):
    title: str
    day: date
    writes: list[LineToWrite]


class DemoView(BaseModel):
    started: bool
    step: int
    scenes: list[SceneView]
    next: SceneView | None
    real_inbox: bool


class ConversationMessage(BaseModel):
    id: UUID
    direction: Direction
    subject: str
    body: str
    at: datetime


class Conversation(BaseModel):
    customer_id: UUID
    customer_name: str
    messages: list[ConversationMessage]


def demo_view(session: Session, *, real_inbox: bool) -> DemoView:
    agency = get_agency(session)
    monday = agency.demo_monday
    scenes = [_scene(scene, monday) for scene in WEEK] if monday else []
    coming = scenes[agency.demo_step] if agency.demo_step < len(scenes) else None
    return DemoView(
        started=monday is not None,
        step=agency.demo_step,
        scenes=scenes,
        next=coming,
        real_inbox=real_inbox,
    )


def _scene(scene: Scene, monday: date) -> SceneView:
    return SceneView(
        title=scene.title,
        day=monday + timedelta(days=scene.days),
        writes=[
            LineToWrite(customer_name=action.customer, text=action.text)
            for action in scene.actions
            if isinstance(action, Writes)
        ],
    )


def conversations(session: Session) -> list[Conversation]:
    """Every email, seen from the customer's side."""
    messages = session.scalars(select(Message).order_by(Message.at)).all()
    customers = session.scalars(select(Customer).order_by(Customer.name)).all()
    return [
        Conversation(
            customer_id=customer.id,
            customer_name=customer.name,
            messages=[
                ConversationMessage(
                    id=m.id, direction=m.direction, subject=m.subject, body=m.body, at=m.at
                )
                for m in messages
                if m.customer_id == customer.id
            ],
        )
        for customer in customers
    ]
