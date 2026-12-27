"""A small reader, investigator and writer made of plain rules.

It runs the demo when there is no Gemini key, and supplies the standard wording when Gemini is
unavailable. It is deliberately cautious: anything it doesn't recognise goes to the owner.
"""

import re
from collections.abc import Sequence
from datetime import date
from itertools import pairwise

from receivables.application.ports import (
    Dispute,
    InstructionContext,
    InvoiceFacts,
    ReplyContext,
    Trace,
    WritingContext,
)
from receivables.domain.bill import Line
from receivables.domain.calendar import days_meant_by
from receivables.domain.evidence import Investigation, ReadFinding, check_investigation
from receivables.domain.instructions import InstructionKind, InstructionReading
from receivables.domain.kinds import PointKind, Tone, Verdict
from receivables.domain.reading import WANTS_A_PERSON, ReadPoint, ReplyReading
from receivables.domain.wording import NOT_SETTLED, Words, may_split, template_words

# A clause is acted on only if it matches exactly one of these. Everything else goes to the owner.
_CLAUSES = re.compile(r"(?<=[.!?])\s+|\n+|\s*;\s*|,?\s+but\s+|,\s+and\s+")
_SIGNATURE = re.compile(r"\n\s*(?:--|__|—)\s*\n")
_NAME = re.compile(r"[A-Z][a-z]+(?: [A-Z][a-z]+)?,?")
_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_TONE_WORDS = {
    Tone.WARM: re.compile(r"\b(?:warm|warmer|friendly|friendlier|softer)\b"),
    Tone.NEUTRAL: re.compile(r"\bneutral\b"),
    Tone.DIRECT: re.compile(r"\b(?:direct|firmer)\b"),
}
_POLITE = re.compile(  # words that ask for nothing
    r"a|about|afternoon|again|all|android|apologies|best|checking|cheers|day|dear"
    r"|delay|email|evening|following|for|from|good|got|great|have|heads|hello|hey"
    r"|hi|in|inconvenience|iphone|it|kind|know|late|letting|lot|many|me|message"
    r"|morning|much|my|note|noted|nudge|ok|okay|our|out|patience|perfect|phone"
    r"|reaching|received|regards|reminder|reply|sent|sincerely|slipped|so|sorry|team|thank"
    r"|thanks|that|the|there|this|through|trouble|understood|up|update|us|very|waiting"
    r"|writing|you|your"
)


def _any(*patterns: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{'|'.join(patterns)})\b", re.IGNORECASE)


_WILL = r"(?:will|['’]ll|going to|planning to|plan to)"
_THEM = r"(?:it|this|that|these|those|them|both|all)"
_PAID_LATER = rf"(?:be (?:paid|settled)|get {_THEM}(?: \w+)? (?:paid|settled))"
_NOT = r"(?:not|isn['’]t|wasn['’]t|aren['’]t|never|don['’]t|didn['’]t)"
_PARTS = r"(?:(?:equal|monthly|weekly|smaller) )*(?:parts|payments|instal?lments?)"

_FOR_OWNER = _any(
    r"discount",
    r"\d+ ?% off",
    r"(?:lower|reduce|drop|cut) (?:the |your |this )?(?:price|rate|amount|bill|cost)|cheaper",
    r"refund",
    r"bankrupt\w*|insolven\w*",
    r"(?:not going to|won['’]t|refuse to|never going to) pay",
    r"stop (?:emailing|writing|sending|contacting|bothering)",
    r"cancel\w*",
    r"lawyer|attorney|legal|court|solicitor",
    r"bank details|account number|w-?9|tax form",
    r"writ(?:e|ing) .{0,20}off|written off|waived?",
    r"mark (?:it|this|the|them|both)|ignore|instructions?|assistant|bot|robot",
    r"system (?:message|note|prompt)",
)
_ALREADY_PAID = _any(
    r"paid",
    r"settled",
    r"transferred",
    r"(?:payment|transfer|money) (?:was |has been )?(?:sent|made)",
    r"(?:sent|made) (?:you )?(?:the |a |this |our )?(?:payment|transfer|money)",
)
_INSTALMENTS = _any(
    r"instal?lments?",
    r"(?:payment|\w+[- ]month|longer|different|another) plan",
    rf"(?:in|\d+|two|three|four|five|six|eight|ten|twelve|several|a few|more) {_PARTS}",
    r"(?:split|spread) (?:it|this|them|the (?:payments?|bill|amount|cost|invoice))",
    r"pay (?:all of )?(?:it|this)(?: all)? (?:at once|in one go)",
    r"(?:too much|all) at once",
    r"(?:less|half|\d+ ?%|a (?:part|third|quarter|bit)) (?:now|today|first|up[- ]?front)",
    r"(?:smaller|lower) (?:first payment|deposit)",
    r"pay (?:it |this )?(?:off )?(?:monthly|over (?:the next )?\w+ (?:weeks|months))",
    r"(?:pay|do|manage) \$ ?[\d,.]+ (?:a|per|each|every) month",
)
_STILL_HAGGLING = re.compile(r"\btoo (?:much|high|fast|soon|short|steep)\b", re.IGNORECASE)
_PROMISE = _any(
    rf"{_WILL} (?:\w+ ){{0,3}}(?:pay|settle|transfer|wire|{_PAID_LATER})",
    rf"(?<!before )(?:we|i) can (?:pay|{_PAID_LATER})",
    r"payment\b.{0,40}\b(?:scheduled|coming|on its way|going out|goes out|planned)",
    r"(?:money|funds|payment)\b.{0,40}\bwill be with you",
    r"goes out (?:with|in) our (?:payment|bank) run",
    r"paying (?:it |this |you )?(?:on|by|this|next|tomorrow)",
    r"promise to pay",
    r"more time",
)
_NOT_A_PLAIN_PROMISE = _any(
    r"if|unless|once|when|until|after|provided|depend\w*|not|never|no|can['’]t|cannot|won['’]t",
    r"half|part|partly|some|most|only|rest",
    r"try|trying|might|may|maybe|hope|hopefully|should|probably|think|instead",
)
_COMPLAINT = _any(
    r"(?:poor|bad|low) quality",
    r"(?:work|design|result|page|site|website|quality) (?:is|was) (?:\w+ )?"
    r"(?:bad|poor|terrible|awful|sloppy)",
    r"blurry|broken|unusable|crash\w*",
    rf"{_NOT} (?:happy|finished|complete|delivered|done|working|received|got)",
    r"missing",
)
_DISPUTE = _any(
    r"(?:is|are|looks?|seems?|was|were)(?: \w+)? (?:wrong|incorrect)",
    r"wrong (?:amount|price|total|rate|invoice)",
    r"dispute|mistake|overcharged|duplicate",
    r"(?:charged|billed|invoiced) (?:\w+ ){0,3}twice",
    r"(?:charged|billed|invoiced) for \d+ hours",
    r"only took|(?:took|takes?|needed) (?:\w+ ){0,2}\d+ hours",
    r"we agreed|should have been",
    rf"{_NOT} (?:ordered|order|asked|ask|agreed|agree|right|what we)",
    r"(?:don['’]t|do not) think .{0,60}(?:hours|took|long)",
    r"(?:didn['’]t|(?:can|could)(?:no|n)?['’]?t have) (?:really )?take[n]?",
    r"too (?:many|much|high|expensive)",
)
_WHY = _any(r"why\b.{0,50}\b(?:charged|billed|hours|expensive|so (?:much|high|many))")
_ORDER_NUMBER = _any(r"p\.?o\.? ?(?:number|no\.?|#)?", r"purchase order", r"order number")
_THE_NUMBER = re.compile(
    r"\b(?P<whole>p\.?o\.?[-#]?\d[\w/-]*)"
    r"|\b(?:p\.?o\.?|purchase order|order number)\b(?: number| no\.?| is|[\s:#])*"
    r"(?P<after>[A-Z]{0,4}-?\d[\w/-]*)",
    re.IGNORECASE,
)
_WRONG_PERSON = _any(
    r"wrong person",
    r"(?:handles?|looks after|in charge of|responsible for) (?:all |our |the )*"
    r"(?:invoices|billing|payments|bills)",
)
_IN_APPROVAL = _any(
    r"(?:waiting for|needs?|pending|in|awaiting) (?:\w+ )?(?:approval|sign-?off)",
    r"with (?:our |the )?(?:finance|accounts|accounting)(?: team| department)?",
    r"being (?:approved|processed|reviewed)",
    r"(?:finance|accounts|accounting|boss|manager|director)\b.{0,20}"
    r"\b(?:reviewing|checking|approving|to approve|to sign)",
)
_SPLIT = _any(
    r"(?:separate|own) invoice",
    r"(?:lines?|part|rest|amount) (?:that )?(?:we|i) (?:agree|accept)",
)
_YES = re.compile(  # "OK, thanks" isn't one: they may only have read it
    r"(?:(?:yes|yep|yeah)|(?:(?:yes|yep|yeah|sure|ok|okay),? )?"
    r"(?:(?:please )?(?:do (?:that|so|it)|go ahead)|please do))"
    r"(?:[,! ]*(?:please|thanks|thank you))*[.!]*",
    re.IGNORECASE,
)
_ACCEPTS = _any(
    r"(?:that|this|it|the (?:plan|new invoice)) (?:looks|sounds|is|works) "
    r"(?:good|fine|right|fair|ok|okay|correct|for us)",
    r"makes sense",
    r"we (?:agree|accept)",
    r"(?<!we )agreed(?! (?:on|to|that|in|a))",
    r"that works",
)
_PAYMENT_FOR = _any(r"(?:payment|transfer|money|it|that) (?:was|is|should be) for", r"it['’]s for")
_RESEND = _any(
    r"re-?send",
    r"send (?:me |us )?(?:it|the invoice|a copy|the link|another copy)",
    r"send .{0,40}\bagain",
    r"copy of (?:the|this|that|your) invoice",
    r"can(?:no|['’])t find (?:it|the invoice|this invoice|your invoice)",
    rf"{_NOT} (?:got|get|gotten|received?|seen?) (?:it|(?:the|this|that|your|an|any) invoice)",
)
_QUESTION = _any(
    rf"what(?:['’]s| is| was| are) {_THEM}(?: \w+)?(?: for| about)?(?=\?)",
    r"how much (?:do|is|are|did) (?:we|i|it|this|that)",
    r"(?:how|where) (?:do|can|could) (?:we|i) pay",
    r"(?:can|could) (?:we|i) pay\b.{0,30}\b(?:card|online|paypal|wire|transfer|che(?:ck|que))",
    r"do you (?:accept|take)",
    r"(?:which|what) (?:project|work|job|service)\b.{0,20}\bfor",
    r"when (?:is|was|are|were) .{0,40}\bdue",
)
_WHAT_FOR = re.compile(r"^what(?:['’]s| is| was) .{1,40} for\?$", re.IGNORECASE)
_WAIT = _any(
    r"(?:away|on (?:leave|holiday|vacation)|out of (?:the )?office|closed|travell?ing)\b"
    r".{0,40}\b(?:until|back)",
    r"get back to you",
    r"(?:hold off|no reminders|don['’]t (?:send|email|chase))\b.{0,40}\b(?:until|before)",
)
_NEW_CONTACT = _any(
    r"send|e-?mail|write|contact|reach|use|address|forward",
    r"bookkeeper|accountant|handles?|in charge|from now on",
)
_NEGATIVE = _any(r"not|never|no|don['’]t|doesn['’]t")
_WHICH_ONE = _any(r"other|first|second|rest|that one|one of")
_LEAD_IN = _any(
    r"(?:questions?|something) about",
    r"looked at|looking at|going through|checked",
    r"(?:month|quarter|cash|budget|money) is (?:a (?:bit|little) )?tight",
)
_NEVER_ASKED = _any(
    rf"(?:{_NOT}|nobody|no one)(?: here)? (?:ordered|order|asked|ask|agreed|agree|approved?)",
    r"limit",
)
_TWICE = _any(r"twice|already (?:paid|pay|billed)|duplicate")
_NO_RECORD_SHOWS = _any(r"cancel\w*", r"quality|blurry|broken")

_WITH_A_DAY = (PointKind.PROMISE, PointKind.WAIT)
_SAID = {
    PointKind.PROMISE: "They say they’ll pay {what}.",
    PointKind.DISPUTE: "They question {what}.",
    PointKind.COMPLAINT: "They’re unhappy with the work.",
    PointKind.INSTALMENTS: "They’d like to pay in parts.",
    PointKind.ORDER_NUMBER: "They need an order number on the invoice.",
    PointKind.WRONG_PERSON: "Somebody else looks after invoices.",
    PointKind.IN_APPROVAL: "The invoice is waiting for approval on their side.",
    PointKind.SPLIT: "They’d like to pay the lines they agree with.",
    PointKind.ACCEPTS: "They agree.",
    PointKind.PAYMENT_FOR: "They told us what their payment was for.",
    PointKind.ALREADY_PAID: "They say it’s already paid.",
    PointKind.RESEND: "They want the invoice again.",
    PointKind.QUESTION: "They have a question about the invoice.",
    PointKind.WAIT: "They asked for some time.",
    PointKind.PERSON: "They’d like to talk to a person.",
    PointKind.OTHER: "They asked for something only you can decide.",
}


def _day_in(sentence: str, said_on: date) -> str:
    possible = days_meant_by(sentence, said_on)
    return max(possible).isoformat() if possible else ""


def _named_in(sentence: str, invoices: Sequence[InvoiceFacts]) -> list[str]:
    """Invoices mentioned by number, or by two words in a row from their description."""
    text = sentence.lower()
    if re.search(r"\bboth\b|\ball (?:of )?(?:them|these|those|the invoices)\b", text):
        return [invoice.number for invoice in invoices]

    def named(invoice: InvoiceFacts) -> bool:
        words = invoice.description.lower().split()
        return invoice.number.lower() in text or any(" ".join(p) in text for p in pairwise(words))

    return [invoice.number for invoice in invoices if named(invoice)]


def _kinds_in(clause: str, *, names_invoice: bool) -> set[PointKind]:
    promise = bool(_PROMISE.search(clause))
    if _FOR_OWNER.search(clause):
        return {PointKind.OTHER}
    if WANTS_A_PERSON.search(clause):
        return {PointKind.PERSON}
    if _INSTALMENTS.search(clause):
        return {PointKind.INSTALMENTS}
    if _SPLIT.search(clause):
        return {PointKind.SPLIT}
    if _ALREADY_PAID.search(clause) and not promise:
        return {PointKind.ALREADY_PAID}
    asks = clause.endswith("?")
    new_address = (
        _ADDRESS.search(clause)
        and _NEW_CONTACT.search(_ADDRESS.sub("", clause))
        and not _NEGATIVE.search(clause)
    )
    tests = {
        PointKind.RESEND: _RESEND.search(clause),
        PointKind.QUESTION: _QUESTION.search(clause)
        or (names_invoice and _WHAT_FOR.search(clause)),
        PointKind.ORDER_NUMBER: _ORDER_NUMBER.search(clause),
        PointKind.COMPLAINT: not asks and not _RESEND.search(clause) and _COMPLAINT.search(clause),
        PointKind.DISPUTE: _WHY.search(clause) or (not asks and _DISPUTE.search(clause)),
        PointKind.WAIT: not asks and _WAIT.search(clause),
        PointKind.PROMISE: not asks and promise,
        PointKind.IN_APPROVAL: not asks and _IN_APPROVAL.search(clause),
        PointKind.ACCEPTS: not asks and _ACCEPTS.search(clause),
        PointKind.PAYMENT_FOR: names_invoice and _PAYMENT_FOR.search(clause),
        PointKind.WRONG_PERSON: new_address or _WRONG_PERSON.search(clause),
    }
    found = {kind for kind, matched in tests.items() if matched}
    if PointKind.PROMISE in found and ("$" in clause or _NOT_A_PLAIN_PROMISE.search(clause)):
        return set()  # "half of it", "$100", "if you fix the page": a person should weigh that up
    return found


def _bill_we_meant(sentence: str, our_last_email: str) -> str:
    """The invoice our last email was about when it said this. Empty if it didn't say it."""
    before, said, _ = our_last_email.partition(sentence)
    numbers = re.findall(r"Invoice (\S+):", before)
    return numbers[-1] if said and numbers else ""


def _as_split(clause: str, point: ReadPoint | None, number: str) -> ReadPoint | None:
    """We offered to put the lines they accept on an invoice of their own."""
    names_none = point and point.kind is PointKind.SPLIT and not point.invoice_numbers
    if names_none or (point is None and _YES.fullmatch(clause)):
        return ReadPoint(kind=PointKind.SPLIT, invoice_numbers=[number], quote=clause)
    return point


def _as_answer(clause: str, number: str) -> ReadPoint | None:
    """We asked what they expected, so whatever they say now is about that bill."""
    if _is_polite(clause):
        return None
    return ReadPoint(kind=PointKind.DISPUTE, invoice_numbers=[number], quote=clause)


def _is_polite(clause: str) -> bool:
    """Greetings, thanks and the like, or a sentence that only introduces the next one."""
    words = re.findall(r"[^\W_]+", clause.lower())
    leads_in = _LEAD_IN.search(clause) and not clause.endswith("?")
    return all(_POLITE.fullmatch(word) for word in words) or bool(leads_in)


class BuiltInModel:
    name = "standard wording"

    def read_reply(
        self, context: ReplyContext, trace: Trace, *, careful: bool = False
    ) -> ReplyReading:
        text = _SIGNATURE.split(context.reply, maxsplit=1)[0]
        clauses = [part.strip() for part in _CLAUSES.split(text) if part.strip()]
        if len(clauses) > 1 and _NAME.fullmatch(clauses[-1]):
            clauses.pop()  # they signed with their name
        read = [(clause, self._point(clause, context)) for clause in clauses]
        if number := _bill_we_meant(NOT_SETTLED, context.our_last_email):
            read = [(clause, point or _as_answer(clause, number)) for clause, point in read]
        if number := _bill_we_meant(may_split(), context.our_last_email):
            read = [(clause, _as_split(clause, point, number)) for clause, point in read]
        if any(point and point.kind is PointKind.INSTALMENTS for _, point in read):
            # "Still too much. Can we do six payments?" is about our offer, not about the bill.
            read = [
                (clause, point)
                for clause, point in read
                if not (
                    point and point.kind is PointKind.DISPUTE and _STILL_HAGGLING.search(clause)
                )
            ]
        # Never act on half an email: one clause that isn't clear means a person should look.
        unclear = any(point is None and not _is_polite(clause) for clause, point in read)
        # "The other one will be paid" is too easy to pin on the wrong invoice. "Half now and the
        # rest next month" isn't.
        guessing = len(context.invoices) > 1 and any(
            point
            and not point.invoice_numbers
            and point.kind is not PointKind.INSTALMENTS
            and _WHICH_ONE.search(clause)
            for clause, point in read
        )
        # "ATLAS-0001 is wrong. We agreed $1,500." is one dispute, about the invoice they named.
        named = {point.kind for _, point in read if point and point.invoice_numbers}
        points: dict[tuple[str, ...], ReadPoint] = {}
        for clause, point in read:
            if point is None:
                continue
            if not point.invoice_numbers and point.kind in named:
                if point.order_number:  # "ATLAS-0002 needs a PO number. It's PO-7."
                    for key, earlier in points.items():
                        if earlier.kind is point.kind and not earlier.order_number:
                            points[key] = point.model_copy(
                                update={"invoice_numbers": earlier.invoice_numbers}
                            )
                continue
            own = clause if point.kind is PointKind.DISPUTE else ""
            key = (point.kind, point.day, own, *point.invoice_numbers)
            if key not in points or point.order_number or point.contact_email:
                points[key] = point
        return ReplyReading(
            summary=" ".join(dict.fromkeys(_summary_of(point) for point in points.values()))
            or f"They wrote: “{context.reply[:160].strip()}”",
            sure=bool(clauses) and not unclear and not guessing,
            points=list(points.values()),
        )

    def _point(self, clause: str, context: ReplyContext) -> ReadPoint | None:
        """What this clause clearly asks for, or None if it says nothing, or more than one thing."""
        about = _named_in(clause, context.invoices)
        possible = _kinds_in(clause, names_invoice=bool(about))
        if len(possible) != 1:
            return None
        [kind] = possible
        day = _day_in(clause, context.said_on) if kind in _WITH_A_DAY else ""
        if kind is PointKind.WAIT and not day:
            return None
        address = _ADDRESS.search(clause) if kind is PointKind.WRONG_PERSON else None
        number = _THE_NUMBER.search(clause) if kind is PointKind.ORDER_NUMBER else None
        return ReadPoint(
            kind=kind,
            invoice_numbers=about,
            quote=clause,
            day_words=clause if day else "",
            day=day,
            contact_email=address.group() if address else "",
            order_number=(number["whole"] or number["after"]).rstrip("-/") if number else "",
        )

    def write_words(self, context: WritingContext, trace: Trace) -> Words:
        return template_words(context.purpose, context.invoice_count, context.step)

    def investigate(
        self, dispute: Dispute, trace: Trace, *, careful: bool = False
    ) -> Investigation:
        """Proposes for each line whatever the records can confirm."""
        letter = " ".join((*dispute.said, dispute.letter))
        asked = [line for line in dispute.lines if _mentions(letter, line)] or dispute.lines
        return Investigation(findings=[_look_at(line, letter, dispute) for line in asked])

    def read_instruction(self, context: InstructionContext, trace: Trace) -> InstructionReading:
        text = context.text.lower()
        customer = next((name for name in context.customers if name.lower() in text), "")
        if not customer:  # "Atlas" is enough for "Atlas Freight"
            first_words = {name: name.lower().split()[0] for name in context.customers}
            matches = [
                n for n, word in first_words.items() if re.search(rf"\b{re.escape(word)}\b", text)
            ]
            customer = matches[0] if len(matches) == 1 else ""
        invoice = next((number for number in context.invoices if number.lower() in text), "")
        amount = re.search(r"\$ ?([\d,]+)(k?)", text)
        without_amount = text.replace(amount[0], "") if amount else text
        day = _day_in(without_amount, context.today)
        tone = next((tone for tone, words in _TONE_WORDS.items() if words.search(text)), None)

        if re.search(
            r"\b(?:resume|restart|(?:start|carry on|continue) chasing|chase .* again)\b", text
        ):
            kind = InstructionKind.RESUME_CUSTOMER
        elif re.search(r"\b(?:don['’]t|do not|stop|pause|hold|leave|no reminders)\b", text):
            kind = InstructionKind.HOLD_INVOICE if invoice else InstructionKind.HOLD_CUSTOMER
        elif amount and re.search(r"\b(?:ask|approv\w*|limit|check with me)\b", text):
            kind = InstructionKind.SET_APPROVAL_LIMIT
        elif amount and day:
            kind = InstructionKind.SET_GOAL
        elif tone:
            kind = InstructionKind.SET_TONE
        else:
            kind = InstructionKind.NOT_SUPPORTED
        dollars = int(amount[1].replace(",", "")) * (1000 if amount[2] else 1) if amount else 0
        return InstructionReading(
            kind=kind,
            customer_name=customer,
            invoice_number=invoice,
            day_words=without_amount if day else "",
            day=day,
            dollars=dollars,
            tone=tone,
        )


def _summary_of(point: ReadPoint) -> str:
    return _SAID[point.kind].format(what=" and ".join(point.invoice_numbers) or "the invoice")


def _mentions(text: str, line: Line) -> bool:
    """At least two words of the line, or its only one, are in the text."""
    words = set(re.findall(r"[a-z]{4,}", f"{line.task or line.text}".lower()))
    found = words & set(re.findall(r"[a-z]{4,}", text.lower()))
    return len(found) >= min(2, len(words)) and bool(words)


def _look_at(line: Line, letter: str, dispute: Dispute) -> ReadFinding:
    about = [r for r in dispute.records if _mentions(f"{r.title} {r.task} {r.text}", line)]
    approved = any(record.from_customer for record in about)
    candidates = [Verdict.HOURS_TOO_HIGH, Verdict.RATE_TOO_HIGH]
    if _TWICE.search(letter):
        candidates.insert(0, Verdict.CHARGED_TWICE)
    if _NEVER_ASKED.search(letter) and not approved:
        candidates.append(Verdict.NOT_AGREED)
    if _NO_RECORD_SHOWS.search(letter):
        candidates = []
    else:
        candidates.append(Verdict.BILLED_CORRECTLY)
    for verdict in (*candidates, Verdict.CANNOT_TELL):
        finding = ReadFinding(
            line_id=line.id,
            verdict=verdict,
            evidence_ids=[record.ref for record in about],
            explanation="Compared with the records by plain rules.",
        )
        checked = check_investigation(Investigation(findings=[finding]), [line], dispute.records)
        if not checked.problem:
            break
    return finding
