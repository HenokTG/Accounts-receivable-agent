"""A work surface for one customer and one event.

It lives only inside `advance`. From the outside the engine is a pure function, and on the inside
each workflow can still read like a list of steps.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid5

from receivables.domain.bill import NewBill
from receivables.domain.calendar import add_working_days, next_working_day
from receivables.domain.effects import Effect, ReplaceInvoice, Work
from receivables.domain.kinds import (
    Actor,
    CaseKind,
    CaseState,
    Choice,
    Outcome,
    PromiseStatus,
    QuestionKind,
)
from receivables.domain.rules import Rules
from receivables.domain.state import (
    Case,
    CaseData,
    Customer,
    Email,
    HandoverData,
    Invoice,
    Promise,
    Question,
    Transfer,
)

PATIENCE = 5  # working days without an answer from a customer
ANSWER_WITHIN = 3  # working days for our answer, and the customer is told the day
_AGENT_LOOKS_AGAIN = timedelta(hours=1)
_CALL = "I’ll call them"

# What the owner may answer to each question, in the words on the buttons.
ANSWERS: Mapping[QuestionKind, Mapping[Choice, str]] = {
    QuestionKind.CREDIT: {
        Choice.APPROVE: "Send corrected invoice",
        Choice.CHANGE: "Change the credit",
        Choice.REFUSE: "Keep the invoice",
        Choice.TAKE_OVER: _CALL,
    },
    QuestionKind.EXPLAIN: {
        Choice.APPROVE: "Send this explanation",
        Choice.CHANGE: "Give a credit instead",
        Choice.TAKE_OVER: _CALL,
    },
    QuestionKind.RECORDS: {
        Choice.REPLY: "Answer them",
        Choice.CHANGE: "Give a credit",
        Choice.TAKE_OVER: _CALL,
    },
    QuestionKind.SEND_EMAIL: {
        Choice.APPROVE: "Send",
        Choice.CHANGE: "Send my version",
        Choice.REFUSE: "Don’t send",
    },
    QuestionKind.CONTACT: {
        Choice.APPROVE: "Use the new address",
        Choice.REFUSE: "Keep the current one",
    },
    QuestionKind.PLACE_MONEY: {
        Choice.PLACE: "Use it for these invoices",
        Choice.TAKE_OVER: "I’ll sort it out",
    },
    QuestionKind.BIG_PLAN: {
        Choice.APPROVE: "Offer this plan",
        Choice.REFUSE: "No plan",
        Choice.TAKE_OVER: _CALL,
    },
    QuestionKind.HAGGLING: {
        Choice.REPLY: "Answer them",
        Choice.REFUSE: "No plan",
        Choice.TAKE_OVER: _CALL,
    },
    QuestionKind.BROKEN_PLAN: {
        Choice.NEW_DATES: "Set new dates",
        Choice.END_PLAN: "End the plan",
        Choice.TAKE_OVER: _CALL,
    },
    QuestionKind.PAID_ELSEWHERE: {
        Choice.APPROVE: "Yes, it arrived",
        Choice.REFUSE: "No, it isn’t there",
    },
    QuestionKind.ANSWER: {
        Choice.REPLY: "Send my reply",
        Choice.DONE: "No reply needed",
    },
    QuestionKind.NEXT_STEP: {
        Choice.APPROVE: "Send one more reminder",
        Choice.TAKE_OVER: _CALL,
    },
    QuestionKind.REFUND: {
        Choice.DONE: "I’ve refunded it",
        Choice.REFUSE: "No refund",
    },
    QuestionKind.UNREACHABLE: {
        Choice.CHANGE: "Use another address",
        Choice.TAKE_OVER: "I’ll reach them myself",
    },
    QuestionKind.SETTLE: {
        Choice.DONE: "It’s settled",
        Choice.REPLY: "Write to them",
    },
}


class NotPossible(Exception):
    """The owner's or customer's answer can't be carried out. The message says why."""


@dataclass(frozen=True)
class Note:
    """One line in the story the owner reads."""

    title: str
    detail: str = ""
    actor: Actor = Actor.AGENT
    case_id: UUID | None = None
    invoice_ids: tuple[UUID, ...] = ()
    message_id: UUID | None = None
    email_id: UUID | None = None


class _HasId(Protocol):
    @property
    def id(self) -> UUID: ...


def _put[T: _HasId](items: tuple[T, ...], item: T) -> tuple[T, ...]:
    if any(old.id == item.id for old in items):
        return tuple(item if old.id == item.id else old for old in items)
    return (*items, item)


class Desk:
    def __init__(self, customer: Customer, event_id: UUID, rules: Rules, now: datetime) -> None:
        self.customer = customer
        self.rules = rules
        self.now = now
        self.today: date = rules.today(now)
        self.effects: list[Effect] = []
        self.notes: list[Note] = []
        self._event_id = event_id
        self._made = 0

    def new_id(self) -> UUID:
        """The same event always gives the same ids, so the engine stays a pure function."""
        self._made += 1
        return uuid5(self._event_id, str(self._made))

    # Time

    def morning(self, day: date) -> datetime:
        return self.rules.hours.morning(day)

    def in_working_days(self, count: int) -> datetime:
        return self.morning(add_working_days(self.today, count))

    def answer_day(self) -> date:
        return add_working_days(self.today, ANSWER_WITHIN)

    # Looking things up

    def invoice(self, invoice_id: UUID) -> Invoice:
        return next(i for i in self.customer.invoices if i.id == invoice_id)

    def invoices(self, ids: Iterable[UUID]) -> tuple[Invoice, ...]:
        """The ones that are still open, longest overdue first."""
        wanted = set(ids)
        return tuple(i for i in self.customer.open_invoices if i.id in wanted)

    def still_open(self, ids: Iterable[UUID]) -> tuple[Invoice, ...]:
        """The same, but an invoice that was replaced stands for the ones that took its place."""
        found: set[UUID] = set()
        waiting = list(ids)
        while waiting:
            invoice_id = waiting.pop()
            followers = [i.id for i in self.customer.invoices if i.replaces == invoice_id]
            waiting += followers
            if not followers:
                found.add(invoice_id)
        return self.invoices(found)

    def case(self, case_id: UUID) -> Case | None:
        return next((c for c in self.customer.open_cases if c.id == case_id), None)

    def case_about(self, kind: CaseKind, invoice_id: UUID) -> Case | None:
        return next(
            (c for c in self.customer.open_cases if c.kind is kind and invoice_id in c.invoice_ids),
            None,
        )

    def case_on(self, kind: CaseKind, subject_id: UUID) -> Case | None:
        return next(
            (c for c in self.customer.open_cases if c.kind is kind and c.subject_id == subject_id),
            None,
        )

    def unsent(self, email_id: UUID) -> Email | None:
        return next((e for e in self.customer.unsent if e.id == email_id), None)

    def promise_for(self, invoice_id: UUID) -> Promise | None:
        return next(
            (
                p
                for p in self.customer.promises
                if p.invoice_id == invoice_id and p.status is PromiseStatus.OPEN
            ),
            None,
        )

    # Changing things

    def put(self, item: Invoice | Promise | Transfer | Case | Email) -> None:
        customer = self.customer
        match item:
            case Invoice():
                self.customer = replace(customer, invoices=_put(customer.invoices, item))
            case Promise():
                self.customer = replace(customer, promises=_put(customer.promises, item))
            case Transfer():
                self.customer = replace(customer, transfers=_put(customer.transfers, item))
            case Case():
                self.customer = replace(customer, cases=_put(customer.cases, item))
            case Email():
                self.customer = replace(customer, emails=_put(customer.emails, item))

    def do(self, work: Work, *, not_before: datetime | None = None) -> None:
        self.effects.append(Effect(self.new_id(), work, not_before))

    def replace_invoice(
        self, case: Case, invoice: Invoice, bills: tuple[NewBill, ...], credit_cents: int = 0
    ) -> None:
        """The only way to change what a customer owes, and the sums have to add up."""
        if invoice.replacing or not invoice.is_open:
            raise NotPossible(f"{invoice.number} is being changed already.")
        if invoice.paid_cents:
            raise NotPossible("Part of this invoice is already paid, so Stripe can’t replace it.")
        if sum(bill.cents for bill in bills) + credit_cents != invoice.cents:
            raise ValueError("New invoices plus credit must equal the old invoice")
        self.put(replace(invoice, replacing=True))
        self.do(ReplaceInvoice(case.id, invoice.id, bills, credit_cents))

    def change_address(self, address: str) -> None:
        old = (self.customer.email,) if self.customer.email else ()
        known = tuple(dict.fromkeys((*self.customer.known_emails, *old)))
        self.customer = replace(self.customer, email=address, known_emails=known)

    def drop_reply(self) -> None:
        """The owner answers this one, so the agent doesn't."""
        self.customer = replace(self.customer, reply=None)

    def note(
        self,
        title: str,
        detail: str = "",
        *,
        actor: Actor = Actor.AGENT,
        case: Case | None = None,
        invoices: Iterable[Invoice] = (),
        message_id: UUID | None = None,
        email_id: UUID | None = None,
    ) -> None:
        about = tuple(invoice.id for invoice in invoices) or (case.invoice_ids if case else ())
        self.notes.append(
            Note(title, detail, actor, case.id if case else None, about, message_id, email_id)
        )

    # Cases

    def open_case(
        self,
        kind: CaseKind,
        subject_id: UUID,
        state: CaseState,
        data: CaseData,
        *,
        invoice_ids: Iterable[UUID] = (),
    ) -> Case:
        case = Case(
            id=self.new_id(),
            kind=kind,
            subject_id=subject_id,
            state=state,
            data=data,
            opened_at=self.now,
            invoice_ids=tuple(invoice_ids),
            wake_at=self._next_look(state),
        )
        self.put(case)
        return case

    def change_case(
        self,
        case: Case,
        *,
        state: CaseState | None = None,
        data: CaseData | None = None,
        question: Question | None = None,
        subject_id: UUID | None = None,
        invoice_ids: tuple[UUID, ...] | None = None,
        wake_at: datetime | None = None,
    ) -> Case:
        """Every change the owner could notice gets a new version number."""
        state = state or case.state
        changed = replace(
            case,
            state=state,
            data=data or case.data,
            question=question if state is CaseState.OWNER else None,
            subject_id=subject_id or case.subject_id,
            invoice_ids=case.invoice_ids if invoice_ids is None else invoice_ids,
            wake_at=wake_at or self._next_look(state),
            version=case.version + 1,
        )
        self.put(changed)
        return changed

    def close_case(self, case: Case, outcome: Outcome) -> None:
        self.put(
            replace(
                case,
                state=CaseState.CLOSED,
                outcome=outcome,
                question=None,
                wake_at=None,
                version=case.version + 1,
            )
        )

    def ask_owner(
        self,
        case: Case,
        kind: QuestionKind,
        why: str,
        *,
        data: CaseData | None = None,
        answer_by: date | None = None,
        note: str = "",
    ) -> Case:
        question = Question(kind, why, self.now, tuple(ANSWERS[kind]), answer_by)
        wake_at = self.before_closing(answer_by) if answer_by else None
        asked = self.change_case(
            case, state=CaseState.OWNER, data=data, question=question, wake_at=wake_at
        )
        self.note(note or "Asked you to decide", why, case=asked)
        return asked

    def hand_over(
        self,
        kind: QuestionKind,
        why: str,
        data: HandoverData,
        about: Invoice | None = None,
        answer_by: date | None = None,
    ) -> Case:
        """Something only the owner can deal with. Without an invoice, it covers everything."""
        subject_id = about.id if about else self.customer.id
        case = self.case_on(CaseKind.HANDOVER, subject_id) or self.open_case(
            CaseKind.HANDOVER,
            subject_id,
            CaseState.OWNER,
            data,
            invoice_ids=(about.id,) if about else (),
        )
        return self.ask_owner(case, kind, why, data=data, answer_by=answer_by)

    def look_again(self, case: Case, at: datetime | None = None) -> None:
        """Nothing to do yet. This isn't a change, so the version stays the same."""
        self.put(replace(case, wake_at=at or self._next_look(case.state)))

    def before_closing(self, day: date) -> datetime:
        """Late enough to give the owner the day, early enough to still write to the customer."""
        hours = self.rules.hours
        return max(hours.morning(day, hour=hours.closes - 1), self.now + _AGENT_LOOKS_AGAIN)

    def _next_look(self, state: CaseState) -> datetime | None:
        """No open case may be without a next look, or it could be forgotten."""
        match state:
            case CaseState.AGENT:
                return self.now + _AGENT_LOOKS_AGAIN
            case CaseState.CUSTOMER:
                return self.in_working_days(PATIENCE)
            case CaseState.OWNER:
                return self.in_working_days(1)
            case CaseState.RUNNING:
                return self.morning(next_working_day(self.today))
            case CaseState.CLOSED:
                return None
