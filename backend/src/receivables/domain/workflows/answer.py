"""One email with two problems gets one answer. This is where that answer is put together."""

from collections.abc import Iterable
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

from receivables.domain import wording
from receivables.domain.desk import Desk
from receivables.domain.kinds import Area, CaseState, Purpose
from receivables.domain.rules import SUGGESTS
from receivables.domain.state import Block, Case, DisputeData, Invoice, Reply
from receivables.domain.workflows import mail

LONGEST_WAIT = timedelta(minutes=30)


def begin(desk: Desk, message_id: UUID, subject: str, said: str) -> None:
    finish(desk, now=True)  # an answer to an earlier email doesn't wait any longer
    desk.customer = replace(
        desk.customer,
        reply=Reply(
            message_id=message_id,
            subject=wording.answer_subject(subject),
            said=said,
            send_by=desk.now + LONGEST_WAIT,
        ),
    )


def say(
    desk: Desk,
    text: str,
    about: Iterable[Invoice] = (),
    *,
    area: Area = Area.ANSWERS,
    case: Case | None = None,
) -> None:
    """Add a paragraph to the answer that is being put together."""
    reply = desk.customer.reply
    if reply is None:
        return
    ids = (case.id,) if case and case.id not in reply.case_ids else ()
    said = {block.text: block.about for block in reply.blocks}
    before = said.get(text, ())  # the same sentence about two invoices is said once
    said[text] = (*before, *(i.id for i in about if i.id not in before))
    desk.customer = replace(
        desk.customer,
        reply=replace(
            reply,
            blocks=tuple(Block(*block) for block in said.items()),
            areas=(*reply.areas, area),
            case_ids=(*reply.case_ids, *ids),
        ),
    )


def wait_for(desk: Desk, case: Case) -> None:
    """The answer waits a little, so that it can say what a check found."""
    reply = desk.customer.reply
    if reply and case.id not in reply.waiting_for:
        waiting = replace(reply, waiting_for=(*reply.waiting_for, case.id))
        desk.customer = replace(desk.customer, reply=waiting)


def finish(desk: Desk, *, now: bool = False) -> None:
    """Write the answer once every check it waits for is done, or when they've waited too long."""
    reply = desk.customer.reply
    if reply is None:
        return
    busy = [c for i in reply.waiting_for if (c := desk.case(i)) and c.state is CaseState.AGENT]
    if busy and not now and desk.now < reply.send_by:
        return
    for case in busy:
        if isinstance(case.data, DisputeData):
            invoice = desk.invoice(case.subject_id)
            say(desk, wording.checking(invoice, case.data.answer_by), (invoice,), case=case)
    reply = desk.customer.reply or reply
    desk.customer = replace(desk.customer, reply=None)
    if reply.blocks:
        # If any part of it needs the owner's OK, all of it does.
        strictest = min(reply.areas, key=lambda area: desk.rules.trust.get(area, SUGGESTS))
        mail.write(
            desk,
            Purpose.REPLY,
            strictest,
            reply.blocks,
            why=reply.said,
            subject=reply.subject,
            answers=reply.message_id,
            said=reply.said,
            cases=reply.case_ids,
        )


def tell(
    desk: Desk,
    case: Case,
    purpose: Purpose,
    text: str,
    about: Iterable[Invoice],
    *,
    message_id: UUID,
    area: Area = Area.ANSWERS,
    why: str,
    approved: bool = False,
) -> None:
    """Say it in the answer being put together, or in an email of its own if that's gone out."""
    invoices = tuple(about)
    if desk.customer.reply and not approved:
        say(desk, text, invoices, area=area, case=case)
        return
    mail.write(
        desk,
        purpose,
        area,
        [Block(text, tuple(invoice.id for invoice in invoices))],
        invoices=invoices,
        why=why,
        answers=message_id,
        cases=(case.id,),
        approved=approved,
    )
