"""The fixed vocabulary of the system. Nothing in this package touches a database or a network."""

from enum import StrEnum


class InvoiceStatus(StrEnum):
    OPEN = "open"
    PAID = "paid"
    VOID = "void"
    UNCOLLECTIBLE = "uncollectible"


class PointKind(StrEnum):
    """Everything a customer's reply can say, as far as the agent is concerned.

    There is deliberately no way to mark an invoice paid, change an amount or give a discount.
    """

    PROMISE = "promise"
    DISPUTE = "dispute"
    COMPLAINT = "complaint"
    INSTALMENTS = "instalments"
    ORDER_NUMBER = "order_number"
    WRONG_PERSON = "wrong_person"
    IN_APPROVAL = "in_approval"
    SPLIT = "split"
    ACCEPTS = "accepts"
    PAYMENT_FOR = "payment_for"
    ALREADY_PAID = "already_paid"
    RESEND = "resend"
    QUESTION = "question"
    WAIT = "wait"
    PERSON = "person"
    OTHER = "other"


class CaseKind(StrEnum):
    """Why something isn't moving. Each kind is a small workflow of its own."""

    DISPUTE = "dispute"
    PLAN = "plan"
    STUCK = "stuck"
    PAYMENT = "payment"  # money arrived, and it isn't clear what for
    UNANSWERED = "unanswered"  # we asked them something
    HANDOVER = "handover"  # only the owner can deal with it
    EMAIL = "email"  # an email that needs the owner's OK


class CaseState(StrEnum):
    """Who has to do something next."""

    AGENT = "agent"
    CUSTOMER = "customer"
    OWNER = "owner"
    RUNNING = "running"  # an agreed plan is being paid
    CLOSED = "closed"


class Outcome(StrEnum):
    PAID = "paid"
    AGREED = "agreed"
    QUIET = "quiet"  # they didn't object, so it's settled
    BY_OWNER = "by_owner"
    DROPPED = "dropped"  # overtaken by something else


class QuestionKind(StrEnum):
    """What the owner can be asked to decide."""

    CREDIT = "credit"  # the bill looks wrong: send a corrected invoice?
    EXPLAIN = "explain"  # the bill looks right, but the answer rests on the contract
    RECORDS = "records"  # here are the records, without a suggestion
    SEND_EMAIL = "send_email"
    CONTACT = "contact"
    PLACE_MONEY = "place_money"
    BIG_PLAN = "big_plan"  # they want to pay in parts, but the invoice is above the limit
    HAGGLING = "haggling"  # they want more than the limits allow
    BROKEN_PLAN = "broken_plan"
    PAID_ELSEWHERE = "paid_elsewhere"
    ANSWER = "answer"  # they wrote something only the owner can answer
    NEXT_STEP = "next_step"  # the agent has done what it can: one more reminder, or a call?
    REFUND = "refund"
    UNREACHABLE = "unreachable"
    SETTLE = "settle"  # the owner took over and closes the case when it's done


class Choice(StrEnum):
    APPROVE = "approve"
    CHANGE = "change"
    REFUSE = "refuse"
    TAKE_OVER = "take_over"
    REPLY = "reply"
    PLACE = "place"
    NEW_DATES = "new_dates"
    END_PLAN = "end_plan"
    DONE = "done"


class Area(StrEnum):
    """Trust is earned separately for each of these."""

    REMINDERS = "reminders"
    ANSWERS = "answers"
    EXPLANATIONS = "explanations"
    INSTALMENTS = "instalments"


class Purpose(StrEnum):
    """Why an email is written."""

    REMINDER = "reminder"
    ASK_WHY = "ask_why"
    MISSED_PROMISE = "missed_promise"
    EARLY_CHECK = "early_check"
    MISSED_PAYMENT = "missed_payment"  # an instalment
    REPLY = "reply"
    EXPLANATION = "explanation"
    CORRECTION = "correction"
    PLAN = "plan"
    WHICH_INVOICE = "which_invoice"
    NEW_CONTACT = "new_contact"
    MORE_TIME = "more_time"
    OWNER_REPLY = "owner_reply"


class EmailState(StrEnum):
    WRITING = "writing"
    ASKING = "asking"  # waiting for the owner's OK
    READY = "ready"
    SENT = "sent"
    CANCELLED = "cancelled"
    FAILED = "failed"


class PromiseStatus(StrEnum):
    OPEN = "open"
    KEPT = "kept"
    MISSED = "missed"
    REPLACED = "replaced"


class Verdict(StrEnum):
    """What the records say about one disputed line."""

    BILLED_CORRECTLY = "billed_correctly"
    HOURS_TOO_HIGH = "hours_too_high"
    RATE_TOO_HIGH = "rate_too_high"
    CHARGED_TWICE = "charged_twice"
    NOT_AGREED = "not_agreed"
    CANNOT_TELL = "cannot_tell"


class RecordKind(StrEnum):
    TIME = "time"
    CLAUSE = "clause"
    EMAIL = "email"
    INVOICE = "invoice"


class Direction(StrEnum):
    IN = "in"
    OUT = "out"


class Tone(StrEnum):
    WARM = "warm"
    NEUTRAL = "neutral"
    DIRECT = "direct"


class Actor(StrEnum):
    AGENT = "agent"
    OWNER = "owner"
    CUSTOMER = "customer"
    STRIPE = "stripe"
