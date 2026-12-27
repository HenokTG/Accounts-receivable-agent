"""How emails are put together.

The model writes only an opening and a closing. Code writes everything a customer could act on:
invoice numbers, amounts, dates, findings and links.
"""

import html
import re
from collections.abc import Sequence
from datetime import date
from uuid import UUID

from pydantic import BaseModel, Field

from receivables.domain.calendar import format_day
from receivables.domain.evidence import Finding
from receivables.domain.kinds import Purpose
from receivables.domain.money import format_money
from receivables.domain.offers import Offer
from receivables.domain.state import Invoice, Transfer

SIGNED_BY_AI = (
    "This email was written by our AI assistant. If you’d rather talk to a person, just say so."
)


class Words(BaseModel):
    opening: str = Field(description="One or two sentences that open the email")
    closing: str = Field(description="One or two sentences that close the email")


_NUMBER_WORDS = (
    r"two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty"
    r"|fifty|sixty|seventy|eighty|ninety|hundreds?|thousands?|half|quarter|percent|dollars?"
)
_NOT_ALLOWED = (
    (rf"\d|\b(?:{_NUMBER_WORDS})\b", "a number"),
    (r"[$€£%]", "an amount"),
    (r"https?:|www\.|\S+@\S+", "a link or address"),
    (
        r"\b(?:discount|waive|refund|instal?lments?|payment plan|write[- ]off|late fee|interest"
        r"|exten(?:d|sion)|reduc(?:e|ed|tion)|credit note)\b",
        "an offer or a charge",
    ),
    (
        r"\b(?:don['’]t|do not|no longer|no need to|needn['’]t) (?:have to |need to )?(?:pay|owe)\b"
        r"|\b(?:paid in full|settled|cancell?ed|forgiven)\b",
        "a claim about what is owed",
    ),
    (
        r"\b(?:lawyer|attorney|legal|court|sue|lawsuit|collections? agency"
        r"|credit (?:score|rating))\b",
        "a legal threat",
    ),
    (r"\b(?:limit|maximum|at most|policy|approved by)\b", "a hint about the owner’s limits"),
    (r"[{}\[\]<>]", "a placeholder"),
)
_MAX_LENGTH = 420


def problem_with(words: Words) -> str | None:
    """Why the model's words can't be used, or None. If there is a reason, a template is used."""
    for text in (words.opening, words.closing):
        if not text.strip():
            return "it left a part empty"
        if len(text) > _MAX_LENGTH:
            return "it was too long"
        for pattern, what in _NOT_ALLOWED:
            if re.search(pattern, text, re.IGNORECASE):
                return f"it contained {what}"
    if re.search(r"\babove\b", words.opening, re.IGNORECASE) or re.search(
        r"\bbelow\b", words.closing, re.IGNORECASE
    ):
        return "it pointed the wrong way"  # the facts stand between the two
    return None


def template_words(purpose: Purpose, count: int, step: int = 0) -> Words:
    """Plain wording used when the model is unavailable or breaks a rule."""
    one = count == 1
    these = "invoice below is" if one else "invoices below are"
    if_wrong = "If we’ve misunderstood anything, just reply and we’ll put it right."
    match purpose:
        case Purpose.REMINDER if step == 0:
            return Words(
                opening=f"We hope you’re well. This is a quick reminder that the {these} past due.",
                closing="If payment is already on its way, please ignore this. "
                "If anything looks wrong, just reply and we’ll look into it.",
            )
        case Purpose.REMINDER:
            return Words(
                opening=f"We’re following up on our last email, as the {these} still unpaid.",
                closing="Could you tell us when to expect payment? "
                "If something is holding it up, just reply and let us know.",
            )
        case Purpose.ASK_WHY:
            return Words(
                opening=f"We haven’t heard back from you, and the {these} still unpaid. "
                "We’d like to help if something is in the way.",
                closing="A short answer is enough, and we’ll take it from there.",
            )
        case Purpose.MISSED_PROMISE:
            return Words(
                opening="Thank you for telling us when you planned to pay. "
                "That payment hasn’t reached us yet.",
                closing="Could you check that it went through, or give us a new date?",
            )
        case Purpose.EARLY_CHECK:
            return Words(
                opening=f"The {these} due soon, and we’d like to make sure nothing is in the way.",
                closing="If all is well, there’s nothing you need to do.",
            )
        case Purpose.MISSED_PAYMENT:
            return Words(
                opening="This is a friendly note. A payment we agreed on hasn’t reached us yet.",
                closing="If it’s already on its way, thank you. If something came up, tell us.",
            )
        case Purpose.CORRECTION:
            return Words(
                opening="Thank you for your patience while we checked this.",
                closing="If anything still looks wrong, just reply and we’ll look again.",
            )
        case Purpose.EXPLANATION:
            return Words(
                opening="Thank you for raising this. We’ve checked it against our records.",
                closing="If you see it differently, reply and tell us what we’ve missed.",
            )
        case Purpose.PLAN:
            return Words(
                opening="Thank you for working this out with us.",
                closing="If anything changes on your side, tell us early and we’ll look at it.",
            )
        case Purpose.WHICH_INVOICE:
            return Words(
                opening="Thank you for your payment.",
                closing="A short reply with the invoice number is all we need.",
            )
        case Purpose.NEW_CONTACT:
            return Words(
                opening="We’ve been told that you’re the right person for our invoices.",
                closing="If that isn’t right, please tell us who to write to.",
            )
        case Purpose.MORE_TIME:
            return Words(
                opening="We’re sorry, but this is taking us longer than we said.",
                closing="Reminders stay paused until you have an answer from us.",
            )
        case _:
            return Words(opening="Thank you for getting back to us.", closing=if_wrong)


# Paragraphs, all written by code


def _names(invoices: Sequence[Invoice]) -> str:
    numbers = [invoice.number for invoice in invoices]
    if len(numbers) == 1:
        return f"Invoice {numbers[0]}"
    return f"Invoices {', '.join(numbers[:-1])} and {numbers[-1]}"


def _date(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def details(invoice: Invoice) -> str:
    """The due date only: "12 days overdue" could be wrong once a waiting email is approved."""
    rows = [
        f"Invoice {invoice.number}: {format_money(invoice.owed, invoice.currency)}, "
        f"due {_date(invoice.due_on)}"
    ]
    if invoice.description:
        rows.append(invoice.description)
    if invoice.order_number:
        rows.append(f"Your order number: {invoice.order_number}")
    if invoice.pay_url:
        rows.append(f"View and pay: {invoice.pay_url}")
    return "\n".join(rows)


def total(invoices: Sequence[Invoice]) -> str:
    owed = sum(invoice.owed for invoice in invoices)
    return f"Total: {format_money(owed, invoices[0].currency)}"


def promise_noted(invoices: Sequence[Invoice], day: date) -> str:
    return f"{_names(invoices)}: we’ve noted that you’ll pay on {format_day(day)}."


def ask_day(invoices: Sequence[Invoice]) -> str:
    return f"{_names(invoices)}: which day should we expect the payment?"


def ask_why(invoices: Sequence[Invoice]) -> str:
    what = "the invoice" if len(invoices) == 1 else "the invoices"
    return f"Is something wrong with {what}, is it waiting for approval, or do you need more time?"


def ask_early() -> str:
    return (
        "Did it reach the right person, and does it have everything you need to pay it, "
        "such as an order number?"
    )


def checking(invoice: Invoice, answer_by: date) -> str:
    return (
        f"Invoice {invoice.number}: we’ve paused reminders and are checking this against our "
        f"records. You’ll hear from us by {format_day(answer_by)}."
    )


def may_split() -> str:
    return (
        "If you’d like to pay the lines you agree with in the meantime, tell us and we’ll put "
        "them on an invoice of their own."
    )


def with_a_person(answer_by: date) -> str:
    return f"A person on our team will answer you by {format_day(answer_by)}."


def _bullets(findings: Sequence[Finding]) -> str:
    return "\n".join(f"• {finding.reason}" for finding in findings if finding.reason)


def explained(invoice: Invoice, findings: Sequence[Finding]) -> str:
    return f"Invoice {invoice.number}, checked against our records:\n{_bullets(findings)}"


def corrected(
    invoice: Invoice, old_number: str, findings: Sequence[Finding], credit_cents: int
) -> str:
    credit = format_money(credit_cents, invoice.currency)
    rows = [f"We’ve corrected invoice {old_number} and taken off {credit}."]
    if listed := _bullets(findings):
        rows.append(listed)
    rows.append(f"Invoice {invoice.number} replaces the old one:")
    return "\n".join(rows)


NOT_SETTLED = "our records don’t settle this on their own"


def ask_for_detail(invoice: Invoice, lines: Sequence[str]) -> str:
    named = " and ".join(f"“{line}”" for line in lines)
    return (
        f"Invoice {invoice.number}: {NOT_SETTLED}. "
        f"What did you expect for {named}, and what is that based on?"
    )


def plan_after_dispute(invoice: Invoice) -> str:
    return (
        f"Invoice {invoice.number}: we can talk about paying in parts as soon as your question "
        "about it is settled."
    )


def plan_link(case_id: UUID) -> str:
    """Stands in for the plan's secret address, which is filled in when the email is written."""
    return f"{{plan:{case_id}}}"


def offer(invoice: Invoice, what: Offer, case_id: UUID) -> str:
    whole = format_money(invoice.owed, invoice.currency)
    rows = [
        f"Invoice {invoice.number}: we can split the {whole} into {len(what.payments)} payments."
    ]
    rows += [
        f"• {format_money(payment.cents, invoice.currency)} by {format_day(payment.due_on)}"
        for payment in what.payments
    ]
    rows.append("If a payment is missed, the rest falls due at once.")
    rows.append(f"See the plan and agree to it: {plan_link(case_id)}")
    return "\n".join(rows)


def no_plan(invoice: Invoice) -> str:
    return (
        f"Invoice {invoice.number}: we’re sorry, but we can’t split this one into payments. "
        "Which day should we expect it?"
    )


def payment_used(amount: str, invoices: Sequence[Invoice]) -> str:
    names = _names(invoices)
    return f"Thank you. We’ve used your payment of {amount} for {names[0].lower()}{names[1:]}."


def confirm_offer(case_id: UUID) -> str:
    return f"To agree to the plan, please confirm it on its own page: {plan_link(case_id)}"


def plan_agreed(old_number: str, count: int) -> str:
    return (
        f"Your plan is set. We’ve replaced invoice {old_number} with {count} invoices, "
        "one for each payment:"
    )


def plan_moved() -> str:
    return "These are the new dates for your plan:"


def plan_over() -> str:
    return "A payment was missed, so the plan has ended and the rest is due now:"


def split_done(accepted: Invoice, questioned: Invoice) -> str:
    return (
        f"The lines you agree with are now on invoice {accepted.number}. The ones you question "
        f"are on invoice {questioned.number}, and we’re still looking into those."
    )


def number_added(invoice: Invoice) -> str:
    return (
        f"Invoice {invoice.number} now carries your order number, {invoice.order_number}. "
        "Its own number, the amount and the due date stay the same."
    )


def ask_order_number(invoices: Sequence[Invoice]) -> str:
    return f"{_names(invoices)}: which order number should we put on it?"


def ask_who_pays() -> str:
    return "Who looks after your invoices? Please send us their email address."


def contact_noted() -> str:
    return "Thank you for the new contact. We’ll confirm it on our side before we write to them."


def ask_when_approved(invoices: Sequence[Invoice]) -> str:
    return f"{_names(invoices)}: which day do you expect it to be approved and paid?"


def which_invoice(transfer: Transfer, invoices: Sequence[Invoice]) -> str:
    amount = format_money(transfer.cents, transfer.currency)
    rows = [f"We received {amount} on {format_day(transfer.arrived_on)}. Which invoice is it for?"]
    rows += [f"• {i.number}: {format_money(i.owed, i.currency)}" for i in invoices]
    return "\n".join(rows)


def more_time(answer_by: date, invoice: Invoice | None = None) -> str:
    about = f"Invoice {invoice.number}: we" if invoice else "We"
    return (
        f"{about} said you’d have an answer by today. We need a little longer, and you’ll hear "
        f"from us by {format_day(answer_by)}."
    )


def checking_bank(invoices: Sequence[Invoice]) -> str:
    return f"{_names(invoices)}: thank you. We’ve stopped the reminders and will check our bank."


def not_in_bank(invoices: Sequence[Invoice]) -> str:
    return (
        f"{_names(invoices)}: we couldn’t find this payment at our bank. Could you send us the "
        "date, the amount and the reference you used?"
    )


def quiet_until(day: date) -> str:
    return f"We’ll hold off on reminders until {format_day(day)}."


# The whole email


def compose(*, customer_name: str, agency_name: str, words: Words, blocks: Sequence[str]) -> str:
    parts = [
        f"Hi {customer_name} team,",
        words.opening.strip(),
        *blocks,
        words.closing.strip(),
        f"Accounts team\n{agency_name}",
        SIGNED_BY_AI,
    ]
    return "\n\n".join(parts)


def subject_for(purpose: Purpose, invoices: Sequence[Invoice], step: int = 0) -> str:
    one = len(invoices) == 1
    what = invoices[0].number if one else f"{len(invoices)} invoices"
    match purpose:
        case Purpose.REMINDER:
            prefix = "Reminder" if step == 0 else "Second reminder"
            return f"{prefix}: {what} {'is' if one else 'are'} past due"
        case Purpose.ASK_WHY:
            return f"Can we help with {what}?"
        case Purpose.MISSED_PROMISE:
            return f"Checking on your payment: {what}"
        case Purpose.EARLY_CHECK:
            return f"Is everything in place for {what}?"
        case Purpose.MISSED_PAYMENT:
            return f"Your payment plan: {what}"
        case Purpose.CORRECTION:
            return f"Your corrected invoice {what}"
        case Purpose.PLAN:
            return f"Your payment plan: {what}"
        case Purpose.NEW_CONTACT:
            return f"Open for you: {what}"
        case Purpose.WHICH_INVOICE:
            return "Which invoice is your payment for?"
        case _:
            return f"About {what}" if invoices else "About your email"


def answer_subject(subject: str) -> str:
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


def text_to_html(text: str) -> str:
    """A plain, readable HTML version of the same words. "Label: link" lines become a named link."""

    def line_html(line: str) -> str:
        if match := re.fullmatch(r"(?:([^:\n]{1,80}): )?(https?://\S+)", line.strip()):
            label, url = match.groups()
            return f'<a href="{html.escape(url)}">{html.escape(label or url)}</a>'
        return html.escape(line, quote=False)

    paragraphs = (
        f"<p>{'<br>'.join(line_html(line) for line in paragraph.splitlines())}</p>"
        for paragraph in text.split("\n\n")
    )
    return f'<div dir="ltr">{"".join(paragraphs)}</div>'
