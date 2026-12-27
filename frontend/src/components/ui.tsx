import type { ButtonHTMLAttributes, ReactNode } from "react";
import { Link } from "react-router";
import type { Shapes } from "../api/client";

const LOOKS = {
  primary: "bg-accent text-white hover:brightness-110",
  plain: "border border-line bg-surface hover:bg-sunken",
  quiet: "text-accent-ink hover:bg-accent-soft",
} as const;

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  look?: keyof typeof LOOKS;
  busy?: boolean;
};

export function Button({ look = "plain", busy = false, children, ...rest }: ButtonProps) {
  return (
    <button
      type="button"
      {...rest}
      disabled={busy || rest.disabled}
      aria-busy={busy}
      className={`inline-flex min-h-10 items-center justify-center gap-2 rounded-lg px-4 py-2 text-sm font-medium transition disabled:cursor-not-allowed disabled:opacity-60 ${LOOKS[look]}`}
    >
      {busy && (
        <span className="size-4 animate-spin rounded-full motion-reduce:animate-none border-2 border-current border-r-transparent" />
      )}
      {children}
    </button>
  );
}

export function Card({ children, className = "" }: { children: ReactNode; className?: string }) {
  return (
    <section className={`rounded-2xl border border-line bg-surface p-4 sm:p-6 ${className}`}>
      {children}
    </section>
  );
}

export function PageTitle({ children, note }: { children: ReactNode; note?: ReactNode }) {
  return (
    <header className="mb-6">
      <h1 className="text-2xl font-semibold tracking-tight">{children}</h1>
      {note && <p className="mt-1 max-w-prose text-muted">{note}</p>}
    </header>
  );
}

/** A heading with what belongs to it. */
export function Section({
  title,
  note,
  action,
  children,
}: {
  title: string;
  note?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="mt-8">
      <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
        <div>
          <h2 className="text-lg font-semibold">{title}</h2>
          {note && <p className="text-sm text-muted">{note}</p>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

const TONES = {
  bad: "bg-bad-soft text-bad",
  warn: "bg-warn-soft text-warn",
  good: "bg-good-soft text-good",
  accent: "bg-accent-soft text-accent-ink",
  calm: "bg-sunken text-muted",
} as const;

export type Tone = keyof typeof TONES;

export function Pill({ tone, children }: { tone: Tone; children: ReactNode }) {
  return (
    <span
      className={`inline-block whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-medium ${TONES[tone]}`}
    >
      {children}
    </span>
  );
}

const CASE_STATES: Record<Shapes["CaseState"], { label: string; tone: Tone }> = {
  owner: { label: "Waits for you", tone: "warn" },
  agent: { label: "I’m working on it", tone: "accent" },
  customer: { label: "Waits for them", tone: "calm" },
  running: { label: "Paying in parts", tone: "accent" },
  closed: { label: "Closed", tone: "calm" },
};

export function CasePill({ state }: { state: Shapes["CaseState"] }) {
  const { label, tone } = CASE_STATES[state];
  return <Pill tone={tone}>{label}</Pill>;
}

export function InvoicePill({ invoice }: { invoice: Shapes["InvoiceView"] }) {
  if (invoice.status === "paid") return <Pill tone="good">Paid</Pill>;
  if (invoice.status !== "open") {
    return <Pill tone="calm">{invoice.status === "void" ? "Replaced" : "Written off"}</Pill>;
  }
  if (invoice.days_late > 0) {
    return (
      <Pill tone="bad">{`${invoice.days_late} ${invoice.days_late === 1 ? "day" : "days"} late`}</Pill>
    );
  }
  return <Pill tone="calm">Not due yet</Pill>;
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="rounded-2xl border border-dashed border-line px-6 py-10 text-center">
      <p className="font-medium">{title}</p>
      {children && <div className="mx-auto mt-2 max-w-md text-muted">{children}</div>}
    </div>
  );
}

export function Alert({ children }: { children: ReactNode }) {
  return (
    <div role="alert" className="mb-4 rounded-xl bg-warn-soft px-4 py-3 text-warn">
      {children}
    </div>
  );
}

/** Shows a loading or error state until there is something to show. */
export function Loaded<T>({
  query,
  children,
}: {
  query: { data: T | undefined; error: Error | null };
  children: (data: T) => ReactNode;
}) {
  if (query.data !== undefined) return children(query.data);
  if (query.error) return <Empty title="This didn’t load">{query.error.message}</Empty>;
  return <p className="py-12 text-center text-muted">Loading…</p>;
}

export function Quote({ children }: { children: ReactNode }) {
  return (
    <blockquote className="whitespace-pre-wrap border-l-2 border-line pl-3 text-muted">
      {children}
    </blockquote>
  );
}

export const FIELD = "rounded-lg border border-line bg-surface px-3 py-2";

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    // biome-ignore lint/a11y/noLabelWithoutControl: the control is always passed in as a child
    <label className="block">
      <span className="mb-1 block text-sm font-medium">{label}</span>
      {children}
    </label>
  );
}

/** Something small behind a link: a card or a story can hold many of them. */
export function Reveal({ title, children }: { title: ReactNode; children: ReactNode }) {
  return (
    <details>
      <summary className="w-fit py-0.5 text-sm font-medium text-accent-ink hover:underline">
        {title}
      </summary>
      <div className="mb-2 mt-1 rounded-lg border border-line p-3">{children}</div>
    </details>
  );
}

/** Something larger that stays closed until somebody wants to see it. */
export function More({ title, children }: { title: ReactNode; children: ReactNode }) {
  return (
    <details className="group rounded-lg border border-line">
      <summary className="px-3 py-2 text-sm font-medium text-accent-ink">{title}</summary>
      <div className="border-t border-line p-3">{children}</div>
    </details>
  );
}

export function BackLink({ to, children }: { to: string; children: ReactNode }) {
  return (
    <Link to={to} className="mb-3 inline-block text-sm font-medium text-accent-ink hover:underline">
      <span aria-hidden="true">← </span>
      {children}
    </Link>
  );
}
