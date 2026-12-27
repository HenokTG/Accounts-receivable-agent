"""A case as the owner sees it: the question, the facts behind it, and the whole story."""

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from receivables.api.views.shared import (
    EmailText,
    InvoiceView,
    NoteView,
    RecordView,
    email_text,
    invoice_view,
    note_views,
    record_view,
)
from receivables.application.books import case_state, load
from receivables.application.doing import records_for
from receivables.application.goals import Outlook, outlook
from receivables.application.services import NotFound, get_agency, local_day
from receivables.application.tracing import Trace, emails_about, trace_of
from receivables.db import models
from receivables.domain.calendar import format_day
from receivables.domain.desk import ANSWERS
from receivables.domain.evidence import Record, reason_for_owner, time_for
from receivables.domain.kinds import (
    CaseKind,
    CaseState,
    Choice,
    Outcome,
    QuestionKind,
    RecordKind,
    Verdict,
)
from receivables.domain.money import format_money
from receivables.domain.state import (
    Case,
    Customer,
    DisputeData,
    EmailData,
    HandoverData,
    Invoice,
    PaymentData,
    PlanData,
    Question,
    StuckData,
)

_MOST_RECORDS = 40
_MOST_CLOSED = 50

Needs = Literal["nothing", "text", "draft", "amount", "day", "invoices", "address"]
_NEEDS: Mapping[tuple[QuestionKind, Choice], Needs] = {
    (QuestionKind.SEND_EMAIL, Choice.CHANGE): "draft",
    (QuestionKind.UNREACHABLE, Choice.CHANGE): "address",
}
_USUALLY_NEEDS: Mapping[Choice, Needs] = {
    Choice.CHANGE: "amount",
    Choice.REPLY: "text",
    Choice.PLACE: "invoices",
    Choice.NEW_DATES: "day",
}
_ENDED: Mapping[Outcome, str] = {
    Outcome.PAID: "Paid",
    Outcome.AGREED: "They agreed",
    Outcome.QUIET: "They didn’t object",
    Outcome.BY_OWNER: "You settled it",
    Outcome.DROPPED: "Something else took its place",
}


class ChoiceView(BaseModel):
    choice: Choice
    label: str
    needs: Needs


class LiftView(BaseModel):
    """What saying yes would do to this invoice's chance, and to the goal's."""

    before_percent: int
    after_percent: int
    goal_before_percent: int
    goal_after_percent: int


class QuestionView(BaseModel):
    kind: QuestionKind
    title: str
    why: str
    asked_at: datetime
    answer_by: date | None
    choices: list[ChoiceView]
    lift: LiftView | None


class FindingView(BaseModel):
    line_text: str
    verdict: Verdict
    reason: str
    credit_cents: int
    contract: bool
    noticed: bool
    refs: list[str]


class PaymentDue(BaseModel):
    due_on: date
    cents: int


class OfferView(BaseModel):
    payments: list[PaymentDue]


class TransferView(BaseModel):
    cents: int
    currency: str
    reference: str
    arrived_on: date


class DraftView(BaseModel):
    to: str | None
    subject: str
    body: str
    written_by: str


class FactsView(BaseModel):
    """Whatever this kind of case is about. The rest stays empty."""

    said: list[str]
    letter: EmailText | None
    findings: list[FindingView]
    records: list[RecordView]
    credit_cents: int
    offer: OfferView | None
    transfer: TransferView | None
    draft: DraftView | None
    order_number: str
    contact: str


class CaseSummary(BaseModel):
    id: UUID
    version: int
    kind: CaseKind
    state: CaseState
    title: str
    customer_id: UUID
    customer_name: str
    invoice_numbers: list[str]
    held_cents: int
    opened_at: datetime
    changed_at: datetime
    next_step: str


class CaseView(CaseSummary):
    latest: str  # the newest line of its story, to show what changed while the owner was reading
    question: QuestionView | None
    facts: FactsView
    invoices: list[InvoiceView]


class CaseDetail(CaseView):
    timeline: list[NoteView]
    trace: Trace


# Lists


def waiting_for_owner(
    session: Session, today: date, found: Outlook | None
) -> list[tuple[CaseView, float]]:
    """Every open question, and how much a yes would lift the goal's chance. Best first."""
    rows = session.scalars(select(models.Case).where(models.Case.state == CaseState.OWNER)).all()
    customers = load(session, {row.customer_id for row in rows})
    views = [_view(session, row, customers[row.customer_id], today, found) for row in rows]

    def lift(view: CaseView) -> float:
        question = view.question
        if question is None or question.lift is None:
            return 0.0
        return question.lift.goal_after_percent - question.lift.goal_before_percent

    ranked = sorted(views, key=lambda view: (-lift(view), -view.held_cents, view.opened_at))
    return [(view, lift(view)) for view in ranked]


def case_list(session: Session, today: date) -> list[CaseSummary]:
    """Open ones first, those that need the owner on top, then the latest closed ones."""
    open_ones = session.scalars(
        select(models.Case).where(models.Case.state != CaseState.CLOSED)
    ).all()
    closed = session.scalars(
        select(models.Case)
        .where(models.Case.state == CaseState.CLOSED)
        .order_by(models.Case.changed_at.desc())
        .limit(_MOST_CLOSED)
    ).all()
    order = (CaseState.OWNER, CaseState.AGENT, CaseState.CUSTOMER, CaseState.RUNNING)
    rows = [*sorted(open_ones, key=lambda row: (order.index(row.state), row.opened_at)), *closed]
    customers, agency = load(session, {row.customer_id for row in rows}), get_agency(session)
    return [summary(row, customers[row.customer_id], today, agency) for row in rows]


def case_detail(session: Session, case_id: UUID, now: datetime) -> CaseDetail:
    row = session.get(models.Case, case_id)
    if row is None:
        raise NotFound
    agency = get_agency(session)
    today = local_day(agency, now)
    customer = load(session, [row.customer_id])[row.customer_id]
    view = _view(session, row, customer, today, outlook(session, agency, today))
    return CaseDetail(
        **dict(view),
        timeline=note_views(session, _story(session, row)),
        trace=trace_of(session, row),
    )


def _story(session: Session, row: models.Case) -> Sequence[models.Note]:
    """Everything about this case, with each email it got or sent."""
    emails = emails_about(session, row.id)
    letters = {email.answers for email in emails if email.answers}
    if message_id := getattr(case_state(row).data, "message_id", None):
        letters.add(message_id)
    query = select(models.Note).where(
        or_(
            models.Note.case_id == row.id,
            models.Note.email_id.in_([email.id for email in emails]),
            models.Note.message_id.in_(letters),
        )
    )
    return session.scalars(query.order_by(models.Note.id)).all()


# One case


def summary(
    row: models.Case, customer: Customer, today: date, agency: models.Agency
) -> CaseSummary:
    case = case_state(row)
    invoices = _covered(customer, case)
    return CaseSummary(
        id=case.id,
        version=case.version,
        kind=case.kind,
        state=case.state,
        title=_title(case, customer, invoices),
        customer_id=customer.id,
        customer_name=customer.name,
        invoice_numbers=[invoice.number for invoice in invoices],
        held_cents=sum(invoice.owed for invoice in invoices),
        opened_at=case.opened_at,
        changed_at=row.changed_at,
        next_step=_next_step(case, invoices, today, agency),
    )


def _view(
    session: Session, row: models.Case, customer: Customer, today: date, found: Outlook | None
) -> CaseView:
    case = case_state(row)
    invoices = _covered(customer, case)
    facts = _facts(session, case, customer, invoices)
    numbers = {invoice.id: invoice.number for invoice in customer.invoices}
    question = None
    if case.question:
        lift = found.after_yes(customer, case) if found else None
        question = QuestionView(
            kind=case.question.kind,
            title=_ask(case.question, customer, invoices, facts),
            why=case.question.why,
            asked_at=case.question.asked_at,
            answer_by=case.question.answer_by,
            choices=[
                ChoiceView(
                    choice=choice,
                    label=ANSWERS[case.question.kind][choice],
                    needs=_needs(case.question.kind, choice),
                )
                for choice in case.question.choices
            ],
            lift=LiftView(
                before_percent=lift[0].percent,
                after_percent=lift[1].percent,
                goal_before_percent=round(found.chance * 100),
                goal_after_percent=round(lift[2] * 100),
            )
            if lift and found
            else None,
        )
    newest = (
        select(models.Note.title)
        .where(models.Note.case_id == case.id)
        .order_by(models.Note.id.desc())
        .limit(1)
    )
    return CaseView(
        **dict(summary(row, customer, today, get_agency(session))),
        latest=session.scalar(newest) or "",
        question=question,
        facts=facts,
        invoices=[invoice_view(invoice, today, numbers) for invoice in invoices],
    )


def _needs(kind: QuestionKind, choice: Choice) -> Needs:
    return _NEEDS.get((kind, choice)) or _USUALLY_NEEDS.get(choice, "nothing")


def _covered(customer: Customer, case: Case) -> tuple[Invoice, ...]:
    """A case without invoices of its own is about everything they owe."""
    if case.invoice_ids:
        wanted = set(case.invoice_ids)
        return tuple(invoice for invoice in customer.invoices if invoice.id in wanted)
    if isinstance(case.data, PaymentData | HandoverData):
        return customer.open_invoices
    return ()


def _facts(
    session: Session, case: Case, customer: Customer, invoices: Sequence[Invoice]
) -> FactsView:
    data = case.data
    message_id = getattr(data, "message_id", None)
    message = session.get(models.Message, message_id) if message_id else None
    facts = FactsView(
        said=[],
        letter=email_text(message) if message else None,
        findings=[],
        records=[],
        credit_cents=0,
        offer=None,
        transfer=None,
        draft=None,
        order_number="",
        contact="",
    )
    match data:
        case DisputeData():
            _add_dispute(session, facts, data, invoices)
        case PlanData():
            facts.said = [data.said]
            if data.offer:
                payments = [
                    PaymentDue(due_on=payment.due_on, cents=payment.cents)
                    for payment in data.offer.payments
                ]
                facts.offer = OfferView(payments=payments)
        case StuckData():
            facts.said = [data.said]
            facts.order_number, facts.contact = data.order_number, data.contact
        case HandoverData():
            facts.said = [data.said] if data.said else []
        case PaymentData():
            transfer = next((t for t in customer.transfers if t.id == data.transfer_id), None)
            if transfer:
                facts.transfer = TransferView(
                    cents=transfer.cents,
                    currency=transfer.currency,
                    reference=transfer.reference,
                    arrived_on=transfer.arrived_on,
                )
        case EmailData():
            _add_draft(session, facts, data, customer)
        case _:
            pass
    return facts


def _add_dispute(
    session: Session, facts: FactsView, data: DisputeData, invoices: Sequence[Invoice]
) -> None:
    facts.said = list(data.said)
    facts.credit_cents = data.credit_cents
    facts.findings = [
        FindingView(
            line_text=finding.line_text,
            verdict=finding.verdict,
            reason=reason_for_owner(finding),  # the line's name is already above it
            credit_cents=finding.credit_cents,
            contract=finding.contract,
            noticed=finding.noticed,
            refs=list(finding.record_refs),
        )
        for finding in data.findings
    ]
    if not invoices:
        return
    invoice = invoices[0]
    on_file = records_for(session, session.get_one(models.Invoice, invoice.id))
    cited = {ref for finding in data.findings for ref in finding.record_refs}
    shown = [record for record in on_file if record.ref in cited] or _nearby(invoice, on_file)
    facts.records = [record_view(record) for record in shown[:_MOST_RECORDS]]


def _nearby(invoice: Invoice, on_file: Sequence[Record]) -> list[Record]:
    """Without a suggestion, the owner gets whatever could matter for this invoice."""
    logged = {record.ref for line in invoice.lines for record in time_for(line, on_file)}
    return [r for r in on_file if r.kind is not RecordKind.TIME or r.ref in logged]


def _add_draft(session: Session, facts: FactsView, data: EmailData, customer: Customer) -> None:
    email = session.get(models.Email, data.email_id)
    if email is None:
        return
    facts.said = [email.said] if email.said else []
    if email.answers:
        letter = session.get(models.Message, email.answers)
        facts.letter = email_text(letter) if letter else None
    facts.draft = DraftView(
        to=customer.email, subject=email.subject, body=email.body, written_by=email.written_by
    )


# In words


def _title(case: Case, customer: Customer, invoices: Sequence[Invoice]) -> str:
    about = _names(invoices) or customer.name
    match case.data:
        case DisputeData():
            return f"Question about {about}"
        case PlanData():
            return f"Payment plan for {about}"
        case StuckData(needs="order_number"):
            return f"{about} needs an order number"
        case StuckData(needs="contact"):
            return f"{about} went to the wrong person"
        case StuckData():
            return f"{about} waits for approval on their side"
        case PaymentData():
            return "A payment without a clear purpose"
        case EmailData():
            return f"An email about {about}"
        case HandoverData():
            return f"Something about {about} needs you"
        case _:
            return f"We asked about {about}"


def _names(invoices: Iterable[Invoice]) -> str:
    numbers = [invoice.number for invoice in invoices]
    return " and ".join(filter(None, [", ".join(numbers[:-1]), *numbers[-1:]]))


def _next_step(case: Case, invoices: Sequence[Invoice], today: date, agency: models.Agency) -> str:
    match case.state:
        case CaseState.CLOSED:
            return _ENDED[case.outcome] if case.outcome else "Closed"
        case CaseState.OWNER:
            by = case.question.answer_by if case.question else None
            promised = f". They expect an answer by {format_day(by)}" if by else ""
            return f"Waits for you{promised}"
        case CaseState.AGENT:
            if any(invoice.replacing for invoice in invoices):
                return "Stripe is replacing the invoice"
            return "I’m working on it"
        case CaseState.RUNNING:
            coming = [invoice for invoice in invoices if invoice.is_open]
            if not coming:
                return "Every payment has arrived"
            first = min(coming, key=lambda invoice: invoice.due_on)
            amount = format_money(first.owed, first.currency)
            late = "was" if first.due_on < today else "is"
            return f"{amount} {late} due on {format_day(first.due_on)}"
        case CaseState.CUSTOMER:
            if case.wake_at is None:
                return "Waits for them"
            acts_on = format_day(local_day(agency, case.wake_at))
            return f"Waits for them. If they stay silent, I act on {acts_on}"


def _ask(
    question: Question, customer: Customer, invoices: Sequence[Invoice], facts: FactsView
) -> str:
    """The question as one short headline."""
    name, about = customer.name, _names(invoices)
    match question.kind:
        case QuestionKind.CREDIT:
            return f"Take {format_money(facts.credit_cents)} off {about}?"
        case QuestionKind.EXPLAIN:
            return f"Explain {about} to {name}?"
        case QuestionKind.RECORDS:
            return f"What’s the answer about {about}?"
        case QuestionKind.SEND_EMAIL:
            return f"Send this email to {name}?"
        case QuestionKind.CONTACT:
            return f"Write to {facts.contact or 'a new contact'} from now on?"
        case QuestionKind.PLACE_MONEY:
            amount = format_money(facts.transfer.cents) if facts.transfer else "this payment"
            return f"What is {amount} from {name} for?"
        case QuestionKind.BIG_PLAN:
            return f"Let {name} pay {about} in parts?"
        case QuestionKind.HAGGLING:
            return f"{name} wants a different plan"
        case QuestionKind.BROKEN_PLAN:
            return f"What now with {name}’s plan?"
        case QuestionKind.PAID_ELSEWHERE:
            return f"Has {name} paid {about} another way?"
        case QuestionKind.ANSWER:
            return f"{name} needs an answer from you"
        case QuestionKind.NEXT_STEP:
            return f"What next with {name}?"
        case QuestionKind.REFUND:
            return f"Refund {name}?"
        case QuestionKind.UNREACHABLE:
            return f"Emails to {name} don’t arrive"
        case QuestionKind.SETTLE:
            return f"You’re dealing with {name}"
