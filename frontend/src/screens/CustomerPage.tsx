import { type ChangeEvent, type ReactNode, useId } from "react";
import { useParams } from "react-router";
import { api, ask, type Shapes, useAction, useCustomer } from "../api/client";
import { Records } from "../components/Evidence";
import { InvoiceList } from "../components/InvoiceList";
import { Timeline } from "../components/Timeline";
import {
  Alert,
  BackLink,
  Card,
  Empty,
  Loaded,
  More,
  Pill,
  Quote,
  Section,
  type Tone,
} from "../components/ui";
import { money, plural, shortDate, weekday } from "../format";
import { CaseList } from "./Cases";

type Customer = Shapes["CustomerDetail"];

export function CustomerPage() {
  const { id = "" } = useParams();
  return <Loaded query={useCustomer(id)}>{(customer) => <File customer={customer} />}</Loaded>;
}

function File({ customer }: { customer: Customer }) {
  return (
    <>
      <BackLink to="/customers">Customers</BackLink>
      <h1 className="text-2xl font-semibold tracking-tight">{customer.name}</h1>
      <p className="mb-6 mt-1 break-words text-muted">
        {[...new Set([customer.email, ...customer.known_emails])].filter(Boolean).join(", ") ||
          "No email address yet"}
      </p>
      {customer.hold_until && (
        <Alert>
          I leave them alone until {weekday(customer.hold_until)}. {customer.hold_reason}
        </Alert>
      )}
      <Habits customer={customer} />

      {customer.cases.length > 0 && (
        <Section title="Cases">
          <CaseList cases={customer.cases} named={false} />
        </Section>
      )}
      <Section title="Invoices">
        <InvoiceList invoices={customer.invoices} />
      </Section>
      {customer.promises.length > 0 && (
        <Section title="Promises">
          <Promises promises={customer.promises} />
        </Section>
      )}
      <Section
        title="Signed scopes"
        note="When they question a bill, I check it against what was agreed."
        action={<Upload customerId={customer.id} />}
      >
        <Scopes scopes={customer.scopes} />
      </Section>
      {customer.emails_on_file.length + customer.hours_on_file.length > 0 && (
        <Section title="Other records">
          <div className="space-y-3">
            {customer.hours_on_file.length > 0 && (
              <Records records={customer.hours_on_file} boxed />
            )}
            {customer.emails_on_file.length > 0 && (
              <Records records={customer.emails_on_file} boxed />
            )}
          </div>
        </Section>
      )}
      <Section title="What happened">
        <Card>
          <Timeline items={customer.timeline} />
        </Card>
      </Section>
    </>
  );
}

function Habits({ customer }: { customer: Customer }) {
  const { paid_invoices, usual_days_late, promises_kept, promises_missed } = customer.habits;
  const promises = promises_kept + promises_missed;
  return (
    <dl className="grid grid-cols-3 gap-4 rounded-2xl border border-line bg-surface p-4 sm:p-6">
      <Habit name="Owes">{money(customer.owed_cents)}</Habit>
      <Habit name={`Usually pays${paid_invoices ? ` (${plural(paid_invoices, "invoice")})` : ""}`}>
        {usual_days_late === null ? "Unknown" : usually(usual_days_late)}
      </Habit>
      <Habit name="Keeps promises">
        {promises ? `${promises_kept} of ${promises}` : "None yet"}
      </Habit>
    </dl>
  );
}

function usually(daysLate: number): string {
  if (daysLate > 0) return `${plural(daysLate, "day")} late`;
  return "On time";
}

function Habit({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div>
      <dt className="text-sm text-muted">{name}</dt>
      <dd className="text-lg font-semibold tracking-tight sm:text-2xl">{children}</dd>
    </div>
  );
}

const PROMISES: Record<Shapes["PromiseStatus"], { label: string; tone: Tone }> = {
  open: { label: "I’m watching it", tone: "accent" },
  kept: { label: "Kept", tone: "good" },
  missed: { label: "Missed", tone: "bad" },
  replaced: { label: "Replaced", tone: "calm" },
};

function Promises({ promises }: { promises: Shapes["PromiseView"][] }) {
  return (
    <ul className="space-y-3">
      {promises.map((promise) => (
        <li key={`${promise.invoice_number} ${promise.day}`}>
          <Card className="space-y-2">
            <p className="flex flex-wrap items-center justify-between gap-2">
              <span>
                <strong>{promise.invoice_number}</strong> by {weekday(promise.day)}
              </span>
              <Pill tone={PROMISES[promise.status].tone}>{PROMISES[promise.status].label}</Pill>
            </p>
            {promise.quote && <Quote>{promise.quote}</Quote>}
          </Card>
        </li>
      ))}
    </ul>
  );
}

function Scopes({ scopes }: { scopes: Shapes["ScopeView"][] }) {
  if (scopes.length === 0) return <Empty title="No signed scope on file" />;
  return (
    <div className="space-y-3">
      {scopes.map((scope) => (
        <More
          key={scope.name}
          title={`${scope.name}, ${shortDate(scope.signed_on)}: ${plural(scope.clauses.length, "clause")}`}
        >
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {scope.clauses.map((clause) => (
              <li key={clause}>{clause}</li>
            ))}
          </ul>
        </More>
      ))}
    </div>
  );
}

function Upload({ customerId }: { customerId: string }) {
  const id = useId();
  const upload = useAction(
    (file: File) =>
      ask(
        api.POST("/api/customers/{customer_id}/scopes", {
          params: { path: { customer_id: customerId } },
          body: { file: file as unknown as string }, // the types only know the file's description
          bodySerializer: () => {
            const form = new FormData();
            form.append("file", file);
            return form;
          },
        }),
      ),
    ({ clauses }) => `Done. I found ${plural(clauses, "clause")}.`,
  );
  function choose(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (file) upload.mutate(file);
    event.target.value = ""; // so that the same file can be chosen again
  }
  return (
    <div>
      <label
        htmlFor={id}
        className="inline-flex min-h-10 cursor-pointer items-center rounded-lg border border-line bg-surface px-4 py-2 text-sm font-medium hover:bg-sunken has-focus-visible:outline-2"
      >
        {upload.isPending ? "Reading…" : "Add a signed scope"}
        <input
          id={id}
          type="file"
          accept=".pdf,.txt"
          disabled={upload.isPending}
          onChange={choose}
          className="sr-only"
        />
      </label>
    </div>
  );
}
