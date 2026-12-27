"""Buttons for showing the agent: start the Fernhill week, play the next scene, move the clock."""

from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from receivables.api.deps import NO_CONTENT, Use, only_owner
from receivables.api.views.demo import Conversation, DemoView, conversations, demo_view
from receivables.application.demo import move_clock, play_next, start_demo
from receivables.application.ports import PretendMailbox, ServiceRefused
from receivables.application.runs import look_quickly
from receivables.application.services import NotFound
from receivables.db.models import Customer, Message
from receivables.domain.kinds import Direction

router = APIRouter(prefix="/api/demo", dependencies=[Depends(only_owner)])


class Move(BaseModel):
    days: int = Field(ge=1, le=60)


class CustomerReply(BaseModel):
    message_id: UUID
    text: str = Field(min_length=1, max_length=5_000)


@router.get("")
def read_demo(services: Use) -> DemoView:
    with services.sessions() as session:
        return demo_view(session, real_inbox=not isinstance(services.mailbox, PretendMailbox))


@router.post("/start", status_code=NO_CONTENT)
def demo_start(services: Use) -> None:
    start_demo(services)


@router.post("/next", status_code=NO_CONTENT)
def demo_next(services: Use) -> None:
    play_next(services)


@router.post("/clock", status_code=NO_CONTENT)
def demo_clock(body: Move, services: Use) -> None:
    move_clock(services, timedelta(days=body.days))


@router.get("/conversations")
def demo_conversations(services: Use) -> list[Conversation]:
    with services.sessions() as session:
        return conversations(session)


@router.post("/reply", status_code=NO_CONTENT)
def demo_reply(body: CustomerReply, services: Use) -> None:
    """Answer as the customer. With a real inbox, the customer just answers the real email."""
    if not isinstance(services.mailbox, PretendMailbox):
        raise ServiceRefused("Answer from the real inbox instead")
    with services.sessions() as session:
        message = session.get(Message, body.message_id)
        if message is None or message.direction is not Direction.OUT:
            raise NotFound
        customer = session.get_one(Customer, message.customer_id)
    services.mailbox.customer_writes(
        customer.email or message.address, body.text.strip(), answers=message.external_id
    )
    look_quickly(services)
