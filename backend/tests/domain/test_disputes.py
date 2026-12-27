"""Disputes: pause, check, then explain or correct. Every credit is the owner's decision."""

from dataclasses import replace
from datetime import date

import pytest

from receivables.domain.bill import Line
from receivables.domain.desk import NotPossible
from receivables.domain.effects import Investigate
from receivables.domain.events import Investigated, InvoiceSeen, WorkFailed
from receivables.domain.evidence import Finding
from receivables.domain.kinds import (
    Area,
    CaseKind,
    CaseState,
    Choice,
    InvoiceStatus,
    Outcome,
    PointKind,
    Purpose,
    QuestionKind,
    Verdict,
)
from receivables.domain.reading import Point
from receivables.domain.state import Case, DisputeData
from tests.domain.world import FREE, NAMES, World, finds

LINES = (Line("L1", "Photo editing", 220_000), Line("L2", "Landing page revisions", 100_000))


def disputed(credit: int = 40_000, **facts: bool) -> World:
    world = World()
    world.find = lambda _: finds(credit, **facts)
    invoice = world.bill(lines=LINES, late=12)
    world.wait(hours=1)
    world.says(PointKind.DISPUTE, invoice)
    world.work()
    return world


def test_a_wrong_bill_becomes_a_suggestion_with_the_amount_worked_out() -> None:
    world = disputed()
    case = world.case(CaseKind.DISPUTE)
    assert world.question() is QuestionKind.CREDIT
    assert case.question
    assert "$2,800" in case.question.why
    assert isinstance(case.data, DisputeData)
    assert case.data.credit_cents == 40_000
    assert case.question.answer_by == world.today.replace(day=21)  # three working days
    assert "You’ll hear from us by Thursday 21 January" in world.last.text
    assert world.invoice("DUNE-0001").is_open  # nothing has changed yet


def test_an_approved_credit_replaces_the_invoice_and_tells_the_customer() -> None:
    world = disputed()
    old = world.invoice("DUNE-0001")
    world.decides(world.case(CaseKind.DISPUTE), Choice.APPROVE)
    world.work()
    new = world.invoice("DUNE-0002")
    assert world.invoice("DUNE-0001").status is InvoiceStatus.VOID
    assert (new.owed, new.late_since) == (280_000, old.late_since)
    assert new.lines[-1].cents == -40_000
    assert world.last.email.purpose is Purpose.CORRECTION
    assert "We’ve corrected invoice DUNE-0001 and taken off $400." in world.last.text
    assert str(new.pay_url) in world.last.text
    world.pays(new)
    assert not world.customer.open_cases


def test_a_bill_without_any_support_is_for_the_owner_to_void() -> None:
    world = disputed(credit=320_000)
    case = world.case(CaseKind.DISPUTE)
    assert world.question() is QuestionKind.RECORDS  # nobody can send an invoice for nothing
    assert case.question
    assert "void DUNE-0001 in Stripe" in case.question.why
    voided = replace(world.bills["in_DUNE-0001"], status=InvoiceStatus.VOID)
    world.happen(InvoiceSeen(voided))
    world.work()
    assert not world.customer.open_cases


def test_a_partly_paid_bill_cannot_be_replaced_so_the_owner_settles_it() -> None:
    world = World()
    world.find = lambda _: finds(40_000)
    invoice = world.bill(lines=LINES, late=12, paid_cents=100_000)
    world.says(PointKind.DISPUTE, invoice)
    world.work()
    case = world.case(CaseKind.DISPUTE)
    assert world.question() is QuestionKind.RECORDS
    assert case.question
    assert "$400 too much, but part of DUNE-0001 is already paid" in case.question.why


def test_the_owner_can_change_the_credit_but_not_beyond_the_invoice() -> None:
    world = disputed()
    case = world.case(CaseKind.DISPUTE)
    for cents in (0, 320_000, 900_000):
        with pytest.raises(NotPossible, match="between"):
            world.decides(case, Choice.CHANGE, cents=cents)
    world.decides(case, Choice.CHANGE, cents=25_000)
    world.work()
    assert world.invoice("DUNE-0002").owed == 295_000


def test_keeping_the_invoice_means_the_owner_answers() -> None:
    world = disputed()
    world.decides(world.case(CaseKind.DISPUTE), Choice.REFUSE)
    assert world.question() is QuestionKind.SETTLE
    world.decides(world.case(CaseKind.DISPUTE), Choice.DONE)
    assert not world.customer.open_cases or world.customer.unsent


def test_a_correct_bill_is_explained_and_silence_closes_the_case() -> None:
    world = disputed(credit=0)
    assert world.case(CaseKind.DISPUTE).state is CaseState.CUSTOMER
    assert "checked against our records" in world.last.text
    world.wait(days=8)
    case = next(c for c in world.customer.cases if c.kind is CaseKind.DISPUTE)
    assert case.outcome is Outcome.QUIET
    assert world.last.email.purpose is Purpose.REMINDER  # still unpaid, so the routine goes on


def test_the_owner_checks_the_contract_before_the_customer_hears_about_it() -> None:
    world = disputed(credit=0, contract=True)
    assert world.question() is QuestionKind.EXPLAIN
    world.decides(world.case(CaseKind.DISPUTE), Choice.APPROVE)
    world.work()
    assert world.last.email.purpose is Purpose.EXPLANATION


def test_one_question_to_the_customer_then_the_owner() -> None:
    world = disputed(credit=0, unclear=True)
    assert "What did you expect for “Design work”" in world.last.text
    world.says(PointKind.DISPUTE)
    world.work()
    assert world.question() is QuestionKind.RECORDS


def test_after_two_answers_the_owner_takes_over() -> None:
    world = disputed(credit=0)
    world.says(PointKind.DISPUTE)
    world.work()
    assert world.case(CaseKind.DISPUTE).state is CaseState.CUSTOMER
    world.says(PointKind.DISPUTE)
    world.work()
    assert world.question() is QuestionKind.SETTLE
    assert "A person on our team will answer you" in world.last.text


def test_a_new_complaint_is_looked_into_before_the_owner_decides() -> None:
    world = disputed()
    seen = world.case(CaseKind.DISPUTE)
    world.find = lambda _: finds(70_000)
    world.says(PointKind.DISPUTE)
    world.work()
    case, data = _dispute(world)
    assert world.question() is QuestionKind.CREDIT
    assert data.credit_cents == 70_000
    assert data.round == 1  # they haven't had an answer yet, so it's the same round
    assert case.version > seen.version  # an old screen can't approve the old suggestion any more
    [*_, latest] = [note for note in world.notes if note.case_id == case.id]
    assert latest.title == "Checked it again, because they wrote more"


def test_what_they_add_while_the_invoice_is_replaced_is_looked_into_too() -> None:
    world = disputed()
    world.decides(world.case(CaseKind.DISPUTE), Choice.APPROVE)
    at_stripe = world.outbox.pop()
    world.says(PointKind.DISPUTE)
    world.find = lambda _: finds(0)
    world.work()  # their email is read while Stripe is still at work
    assert world.case(CaseKind.DISPUTE).state is CaseState.AGENT
    world.outbox.append(at_stripe)
    world.work()
    assert "taken off $400" in world.sent[-2].text
    assert "checked against our records" in world.last.text  # the answer waited for the check
    case, data = _dispute(world)
    assert (case.state, data.round) == (CaseState.CUSTOMER, 1)


def test_the_owner_has_read_everything_they_decide_on() -> None:
    world = World()
    world.find = lambda _: Investigated(NAMES, 1, problem="The time log supports the hours.")
    world.says(PointKind.DISPUTE, world.bill(lines=LINES))
    world.work()
    world.says(PointKind.DISPUTE)
    world.work()
    assert world.question() is QuestionKind.RECORDS  # it's with the owner, so nobody looks again
    world.find = None
    world.decides(world.case(CaseKind.DISPUTE), Choice.CHANGE, cents=50_000)
    world.work()
    assert world.case(CaseKind.DISPUTE).state is CaseState.CUSTOMER
    assert "taken off $500" in world.last.text


def test_agreeing_after_all_isnt_one_more_complaint() -> None:
    world = disputed()
    world.find = None
    world.says(PointKind.ACCEPTS)
    world.work()
    assert world.question() is QuestionKind.CREDIT
    world.decides(world.case(CaseKind.DISPUTE), Choice.APPROVE)
    world.work()
    assert world.case(CaseKind.DISPUTE).state is CaseState.CUSTOMER


def test_an_answer_that_waits_for_the_owner_doesnt_count_as_one() -> None:
    world = World(rules=replace(FREE, trust={**FREE.trust, Area.EXPLANATIONS: 1}))
    world.find = lambda _: finds(0)
    invoice = world.bill(lines=LINES)
    for _ in range(3):
        world.says(PointKind.DISPUTE, invoice)
        world.work()
    case, data = _dispute(world)
    assert (case.state, data.round) == (CaseState.CUSTOMER, 1)
    assert not any(sent.email.answers for sent in world.sent)


def _dispute(world: World) -> tuple[Case, DisputeData]:
    case = world.case(CaseKind.DISPUTE)
    assert isinstance(case.data, DisputeData)
    return case, case.data


def test_quality_complaints_go_straight_to_the_owner() -> None:
    world = World()
    invoice = world.bill()
    world.says(PointKind.COMPLAINT, invoice)
    world.work()
    assert world.question() is QuestionKind.RECORDS
    assert not any(isinstance(effect.work, Investigate) for effect in world.outbox)


def test_two_questions_about_one_bill_get_one_answer() -> None:
    world = World()
    world.find = lambda _: finds(0)
    invoice = world.bill(lines=LINES)
    world.wait(hours=1)
    world.sent.clear()
    world.writes(
        Point(PointKind.DISPUTE, (invoice.id,), "That’s too many hours."),
        Point(PointKind.DISPUTE, (invoice.id,), "And we never asked for revisions."),
    )
    world.work()
    [answer] = world.sent
    assert "checked against our records" in answer.text
    assert "You’ll hear from us by" not in answer.text  # they've just heard
    _, data = _dispute(world)
    assert (len(data.said), data.has_more) == (2, False)


def test_an_angry_customer_hears_once_by_when_a_person_answers() -> None:
    world = World()
    invoice = world.bill()
    for _ in range(3):
        world.says(PointKind.COMPLAINT, invoice)
        world.work()
        world.wait(hours=3)
    assert len(world.sent) == 1
    assert "A person on our team will answer you by Thursday 21 January." in world.last.text
    world.wait(days=1)
    world.says(PointKind.COMPLAINT, invoice)
    question = world.case(CaseKind.DISPUTE).question
    assert question
    assert question.answer_by == date(2027, 1, 21)  # writing again doesn't move the day


def test_more_words_about_a_case_the_owner_has_are_added_without_another_answer() -> None:
    world = World()
    invoice = world.bill()
    world.says(PointKind.COMPLAINT, invoice)
    world.work()
    world.says(PointKind.DISPUTE, invoice)
    world.work()
    case, data = _dispute(world)
    assert len(world.sent) == 1
    assert len(data.said) == 2
    assert case.state is CaseState.OWNER


def test_after_two_rounds_the_owner_knows_the_day_they_were_promised() -> None:
    world = World()
    world.find = lambda _: finds(0)
    invoice = world.bill(lines=LINES)
    for _ in range(3):
        world.says(PointKind.DISPUTE, invoice)
        world.work()
    case = world.case(CaseKind.DISPUTE)
    assert case.question
    assert (case.question.kind, case.question.answer_by) == (
        QuestionKind.SETTLE,
        date(2027, 1, 21),
    )
    world.decides(case, Choice.REPLY, text="Let’s talk on the phone.")
    world.work()
    world.wait(days=7)
    assert world.question() is QuestionKind.SETTLE  # it's still the owner's
    assert not any(sent.email.purpose is Purpose.MORE_TIME for sent in world.sent)


def test_writing_again_after_the_owner_answered_gets_a_new_day() -> None:
    world = World()
    world.find = lambda _: finds(0)
    invoice = world.bill(lines=LINES)
    for _ in range(3):
        world.says(PointKind.DISPUTE, invoice)
        world.work()
    world.decides(world.case(CaseKind.DISPUTE), Choice.REPLY, text="Let’s talk on the phone.")
    world.work()
    world.wait(days=1)
    for _ in range(2):
        world.says(PointKind.DISPUTE, invoice)
        world.work()
    assert "A person on our team will answer you by Friday 22 January." in world.last.text
    assert len(world.sent) == 5  # two answers, the hand-over, the owner's words, one new day


def test_a_disagreement_between_model_and_code_gives_records_without_a_suggestion() -> None:
    world = World()
    world.find = lambda _: Investigated(NAMES, 1, problem="The time log supports the hours.")
    world.says(PointKind.DISPUTE, world.bill())
    world.work()
    case = world.case(CaseKind.DISPUTE)
    assert case.question
    assert case.question.kind is QuestionKind.RECORDS
    assert case.data.credit_cents == 0  # type: ignore[union-attr]


def test_a_failed_investigation_goes_to_the_owner_too() -> None:
    world = World()
    world.fails = ["The model is away."]
    invoice = world.bill()
    world.wait(hours=1)
    world.fails = []
    world.says(PointKind.DISPUTE, invoice)
    read, *_ = world.outbox
    world.outbox.remove(read)
    world._perform(read)
    work = world.outbox.pop().work
    assert isinstance(work, Investigate)
    world.happen(WorkFailed(work, "The model is away."))
    assert QuestionKind.RECORDS in {
        case.question.kind for case in world.customer.open_cases if case.question
    }


def test_they_can_pay_the_lines_they_accept_while_the_rest_waits() -> None:
    world = disputed()
    world.says(PointKind.SPLIT, world.invoice("DUNE-0001"))
    world.work()
    free, questioned = world.invoice("DUNE-0002"), world.invoice("DUNE-0003")
    assert (free.owed, questioned.owed) == (100_000, 220_000)
    case = world.case(CaseKind.DISPUTE)
    assert case.invoice_ids == (questioned.id,)
    assert case.question
    assert case.question.kind is QuestionKind.CREDIT  # still waiting for the owner
    assert case.question.why == "The records support $1,800 of the $2,200."
    assert "The lines you agree with are now on invoice DUNE-0002" in world.last.text


def test_nothing_is_left_to_correct_once_the_lines_they_accept_are_apart() -> None:
    world = disputed(credit=220_000)
    assert world.question() is QuestionKind.CREDIT  # $1,000 of the $3,200 is right
    world.says(PointKind.SPLIT, world.invoice("DUNE-0001"))
    world.work()
    case = world.case(CaseKind.DISPUTE)
    assert case.question
    assert case.question.kind is QuestionKind.RECORDS  # an invoice for $0 can't be sent
    assert "void DUNE-0003 in Stripe" in case.question.why


def test_a_decision_that_takes_too_long_makes_the_agent_ask_for_time() -> None:
    world = disputed()
    world.wait(days=3, hours=8)
    assert world.last.email.purpose is Purpose.MORE_TIME
    assert "Tuesday 26 January" in world.last.text
    assert world.question() is QuestionKind.CREDIT  # nothing was decided for the owner


def test_a_full_payment_leaves_only_the_refund_to_decide() -> None:
    world = disputed()
    world.pays(world.invoice("DUNE-0001"))
    assert world.question() is QuestionKind.REFUND
    world.decides(world.case(CaseKind.DISPUTE), Choice.DONE)
    assert not world.customer.open_cases


def test_the_private_note_never_reaches_the_customer() -> None:
    reason = "Photo editing: 22 hours billed, 18 in our time log."
    world = World()
    finding = Finding("L1", "Photo editing", Verdict.HOURS_TOO_HIGH, ("T1",), reason, 40_000)
    world.find = lambda _: Investigated(NAMES, 1, (finding,))
    world.says(PointKind.DISPUTE, world.bill(lines=LINES))
    world.work()
    world.decides(world.case(CaseKind.DISPUTE), Choice.APPROVE)
    world.work()
    assert reason in world.last.text
