import type { Shapes } from "../api/client";
import { hours, money, plural, shortDate, weekday } from "../format";
import { EmailBody } from "./EmailBody";
import { Icon } from "./icons";
import { EmailDetails } from "./Timeline";
import { More, Pill, Quote, Reveal, type Tone } from "./ui";

type Facts = Shapes["FactsView"];
type RecordOnFile = Shapes["RecordView"];

const VERDICTS: Record<Shapes["Verdict"], { label: string; tone: Tone }> = {
  billed_correctly: { label: "Billed correctly", tone: "good" },
  hours_too_high: { label: "Too many hours", tone: "warn" },
  rate_too_high: { label: "Rate too high", tone: "warn" },
  charged_twice: { label: "Charged twice", tone: "warn" },
  not_agreed: { label: "Never agreed", tone: "warn" },
  cannot_tell: { label: "I can’t tell", tone: "calm" },
};

/** Everything a decision rests on. Each record opens what is behind it. */
export function Evidence({ card }: { card: Shapes["CaseView"] }) {
  const { facts } = card;
  const cited = new Set(facts.findings.flatMap((finding) => finding.refs));
  const others = facts.records.filter((record) => !cited.has(record.ref));
  return (
    <div className="space-y-3 empty:hidden">
      {facts.said.length > 0 && facts.findings.length === 0 && <Said facts={facts} />}
      {facts.findings.length > 0 && (
        <ul className="divide-y divide-line rounded-xl border border-line">
          {facts.findings.map((finding) => (
            <Finding
              key={`${finding.line_text} ${finding.verdict}`}
              finding={finding}
              records={facts.records.filter((record) => finding.refs.includes(record.ref))}
            />
          ))}
        </ul>
      )}
      {others.length > 0 && <Records records={others} />}
      {facts.offer && <Payments payments={facts.offer.payments} />}
      {facts.transfer && <Transfer transfer={facts.transfer} />}
      {facts.order_number && (
        <p>
          Their order number: <strong>{facts.order_number}</strong>
        </p>
      )}
      {facts.contact && (
        <p className="break-words">
          New address: <strong>{facts.contact}</strong>
        </p>
      )}
      {facts.draft && <Draft draft={facts.draft} />}
      {facts.letter && <EmailDetails email={facts.letter} />}
    </div>
  );
}

function Said({ facts }: { facts: Facts }) {
  return (
    <div>
      <h4 className="mb-1 text-sm font-medium">They wrote</h4>
      <Quote>{facts.said.join("\n")}</Quote>
    </div>
  );
}

function Finding({
  finding,
  records,
}: {
  finding: Shapes["FindingView"];
  records: RecordOnFile[];
}) {
  const { label, tone } = VERDICTS[finding.verdict];
  return (
    <li className="space-y-1 p-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="font-medium">{finding.line_text}</span>
        <Pill tone={tone}>{label}</Pill>
        {finding.contract && <Pill tone="warn">Please check</Pill>}
        {finding.credit_cents > 0 && (
          <span className="ml-auto font-medium tabular-nums">−{money(finding.credit_cents)}</span>
        )}
      </div>
      <p className="text-sm text-muted">
        {finding.reason}
        {finding.noticed && " They didn’t ask about this one."}
        {finding.contract && (
          <span className="hidden sm:inline">
            {" "}
            This rests on what was agreed, so please check it yourself.
          </span>
        )}
      </p>
      {records.length > 0 && <Records records={records} />}
    </li>
  );
}

const PLURALS: Record<RecordOnFile["kind"], [string, string]> = {
  time: ["time entry", "time entries"],
  clause: ["clause", "clauses"],
  email: ["email", "emails"],
  invoice: ["earlier invoice", "earlier invoices"],
};

function describe(records: RecordOnFile[]): string {
  const kinds = [...new Set(records.map((record) => record.kind))];
  return kinds
    .map((kind) => {
      const some = records.filter((record) => record.kind === kind);
      const logged = some.reduce((sum, record) => sum + (record.hours ?? 0), 0);
      const count = plural(some.length, ...PLURALS[kind]);
      return logged ? `${count}, ${hours(logged)}` : count;
    })
    .join(" · ");
}

/** The number of records, and behind it every one of them. */
export function Records({ records, boxed = false }: { records: RecordOnFile[]; boxed?: boolean }) {
  const Disclosure = boxed ? More : Reveal;
  return (
    <Disclosure title={describe(records)}>
      <ul className="space-y-3">
        {records.map((record) => (
          <li key={record.ref} className="flex gap-3 text-sm">
            <Icon name={record.kind} className="mt-0.5 size-4 text-muted" />
            <div className="min-w-0 flex-1">
              <p className="flex justify-between gap-3">
                <span className="font-medium">{record.title}</span>
                {record.hours !== null && (
                  <span className="shrink-0 tabular-nums">{hours(record.hours)}</span>
                )}
              </p>
              <p className="text-muted">
                {[shortDate(record.day), record.person].filter(Boolean).join(", ")}
              </p>
              {record.text && record.text !== record.title && (
                <p className="mt-1 whitespace-pre-wrap break-words">{record.text}</p>
              )}
              {record.private_note && (
                <p className="mt-1 text-muted">
                  “{record.private_note}” (your team’s note, which customers never see)
                </p>
              )}
            </div>
          </li>
        ))}
      </ul>
    </Disclosure>
  );
}

export function Payments({ payments }: { payments: Shapes["PaymentDue"][] }) {
  return (
    <ol className="divide-y divide-line rounded-xl border border-line">
      {payments.map((payment) => (
        <li key={payment.due_on} className="flex justify-between gap-3 px-3 py-2">
          {weekday(payment.due_on)}
          <strong className="tabular-nums">{money(payment.cents)}</strong>
        </li>
      ))}
    </ol>
  );
}

function Transfer({ transfer }: { transfer: Shapes["TransferView"] }) {
  return (
    <p>
      <strong>{money(transfer.cents, transfer.currency)}</strong> arrived on{" "}
      {weekday(transfer.arrived_on)},{" "}
      {transfer.reference ? `with the reference “${transfer.reference}”` : "without a reference"}
    </p>
  );
}

function Draft({ draft }: { draft: Shapes["DraftView"] }) {
  return (
    <div className="rounded-xl border border-line">
      <p className="break-words border-b border-line px-3 py-2 text-sm">
        <span className="text-muted">To {draft.to ?? "nobody yet"}: </span>
        <span className="font-medium">{draft.subject}</span>
      </p>
      <div className="max-h-80 overflow-y-auto px-3 py-3">
        <EmailBody text={draft.body} />
      </div>
    </div>
  );
}
