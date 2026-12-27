import { Link } from "react-router";
import { type Shapes, useSession } from "../api/client";
import { longDay, time } from "../format";
import { EmailBody } from "./EmailBody";
import { Icon } from "./icons";
import { Reveal } from "./ui";

const WHO = {
  agent: "The agent",
  owner: "You",
  customer: "The customer",
  stripe: "Stripe",
} as const;

/** What happened, grouped by day, in the order the lines come in. */
export function Timeline({ items, linked }: { items: Shapes["NoteView"][]; linked?: boolean }) {
  const zone = useSession().data?.timezone ?? "UTC";
  const days = new Map<string, Shapes["NoteView"][]>();
  for (const item of items) {
    const day = longDay(item.at, zone);
    days.set(day, [...(days.get(day) ?? []), item]);
  }
  return (
    <div className="space-y-6">
      {[...days].map(([day, notes]) => (
        <section key={day}>
          <h3 className="mb-3 text-sm font-medium text-muted">{day}</h3>
          <ol className="space-y-4">
            {notes.map((note) => (
              <Line key={note.id} note={note} zone={zone} linked={linked ?? false} />
            ))}
          </ol>
        </section>
      ))}
    </div>
  );
}

function Line({ note, zone, linked }: { note: Shapes["NoteView"]; zone: string; linked: boolean }) {
  const link = note.case_id ? `/cases/${note.case_id}` : `/customers/${note.customer_id}`;
  const { customer_name } = note;
  return (
    <li className="flex gap-3">
      <span
        className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-full bg-sunken text-muted"
        title={WHO[note.actor]}
      >
        <Icon name={note.actor} className="size-4" />
        <span className="sr-only">{WHO[note.actor]}:</span>
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline justify-between gap-3">
          <p className="font-medium">
            {linked && note.customer_id ? (
              <Link to={link} className="hover:underline">
                {note.title}
              </Link>
            ) : (
              note.title
            )}
          </p>
          <time dateTime={note.at} className="shrink-0 text-sm tabular-nums text-muted">
            {time(note.at, zone)}
          </time>
        </div>
        {linked && customer_name && !note.title.includes(customer_name) && (
          <p className="text-sm text-muted">{customer_name}</p>
        )}
        {note.detail && (
          <p className="whitespace-pre-wrap break-words text-sm text-muted">{note.detail}</p>
        )}
        {note.email && <EmailDetails email={note.email} />}
      </div>
    </li>
  );
}

const READ = { in: "Read what they wrote", out: "Read the email" } as const;

export function EmailDetails({ email }: { email: Shapes["EmailText"] }) {
  return (
    <Reveal title={READ[email.direction]}>
      <WholeEmail email={email} />
    </Reveal>
  );
}

function WholeEmail({ email }: { email: Shapes["EmailText"] }) {
  return (
    <>
      {email.subject && <p className="mb-2 text-sm font-medium">{email.subject}</p>}
      <EmailBody text={email.body} />
    </>
  );
}
