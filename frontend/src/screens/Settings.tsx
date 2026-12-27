import { type FormEvent, type ReactNode, useState } from "react";
import {
  api,
  ask,
  type Shapes,
  useAction,
  useSession,
  useSettings,
  useSignOut,
} from "../api/client";
import { Button, Card, FIELD, Field, Loaded, PageTitle } from "../components/ui";

type AgencySettings = Shapes["AgencySettings"];
type Area = Shapes["AreaView"];
type Change = (part: Partial<AgencySettings>) => void;

export function Settings() {
  return (
    <>
      <PageTitle note="How much the agent may do on its own, and when.">Settings</PageTitle>
      <Loaded query={useSettings()}>
        {(saved) => (
          // A new start whenever the server's version changes, for example after an instruction.
          <Form key={JSON.stringify(saved.settings)} saved={saved.settings} areas={saved.areas} />
        )}
      </Loaded>
      <SignOutOnPhone />
    </>
  );
}

/** On a wide screen this button is in the sidebar. */
function SignOutOnPhone() {
  const signOut = useSignOut();
  if (!useSession().data?.login_needed) return null;
  return (
    <div className="mt-8 border-t border-line pt-4 lg:hidden">
      <Button busy={signOut.isPending} onClick={() => signOut.mutate(undefined)}>
        Sign out
      </Button>
    </div>
  );
}

function Form({ saved, areas }: { saved: AgencySettings; areas: Area[] }) {
  const [draft, setDraft] = useState(saved);
  const save = useAction(
    (settings: AgencySettings) => ask(api.PUT("/api/settings", { body: settings })),
    () => "Saved.",
  );
  const change: Change = (part) => setDraft({ ...draft, ...part });

  function submit(event: FormEvent) {
    event.preventDefault();
    save.mutate(draft);
  }

  return (
    <>
      <Card className="mb-4 flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="font-semibold">
            {saved.paused ? "The agent is paused" : "Pause everything"}
          </h2>
          <p className="text-sm text-muted">
            {saved.paused
              ? "It still reads the mail and watches payments, but it writes to nobody."
              : "One switch stops every email and every change to an invoice."}
          </p>
        </div>
        <Button
          look={saved.paused ? "primary" : "plain"}
          busy={save.isPending}
          onClick={() => save.mutate({ ...saved, paused: !saved.paused })}
        >
          {saved.paused ? "Start it again" : "Pause"}
        </Button>
      </Card>

      <form onSubmit={submit} className="space-y-4">
        <Trust draft={draft} areas={areas} change={change} />
        <Plans draft={draft} change={change} />
        <Reminders draft={draft} change={change} />
        <Sound draft={draft} change={change} />
        <Button type="submit" look="primary" busy={save.isPending}>
          Save
        </Button>
      </form>
    </>
  );
}

type GroupProps = { draft: AgencySettings; change: Change };

const LEVELS = ["Ask me each time", "Go ahead within my limits", "Go ahead and tell me"];
const AREAS: Record<Shapes["Area"], string> = {
  reminders: "Reminders",
  answers: "Answers to simple questions",
  explanations: "Explanations of a bill",
  instalments: "Payment plans",
};

function Trust({ draft, areas, change }: GroupProps & { areas: Area[] }) {
  return (
    <Group
      title="What it may do alone"
      note="It earns this separately for each kind of decision. Credits always stay with you."
    >
      <div className="divide-y divide-line">
        {areas.map((area) => (
          <label
            key={area.area}
            className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 py-3 first:pt-0 last:pb-0"
          >
            <span>
              <span className="block font-medium">{AREAS[area.area]}</span>
              <span className="block text-sm text-muted">
                {area.approvals === 0
                  ? "No approvals in a row yet"
                  : `${area.approvals} approved in a row without a change`}
              </span>
            </span>
            <select
              value={draft.trust[area.area]}
              onChange={(event) =>
                change({ trust: { ...draft.trust, [area.area]: Number(event.target.value) } })
              }
              className={`${FIELD} w-full sm:w-64`}
            >
              {LEVELS.slice(0, area.highest).map((level, index) => (
                <option key={level} value={index + 1}>
                  {level}
                </option>
              ))}
            </select>
          </label>
        ))}
      </div>
      <Dollars
        label="Ask me first when an email covers more than"
        cents={draft.ask_above_cents}
        onChange={(ask_above_cents) => change({ ask_above_cents })}
      />
    </Group>
  );
}

function Plans({ draft, change }: GroupProps) {
  return (
    <Group
      title="Payment plans"
      note="What it may offer when a customer can’t pay everything at once. Customers never see these limits."
    >
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Dollars
          label="Ask me above"
          cents={draft.plan_above_cents}
          onChange={(plan_above_cents) => change({ plan_above_cents })}
        />
        <Field label="Payments at most">
          <select
            value={draft.plan_payments}
            onChange={(event) => change({ plan_payments: Number(event.target.value) })}
            className={`${FIELD} w-full`}
          >
            <option value={2}>2</option>
            <option value={3}>3</option>
          </select>
        </Field>
        <Count
          label="First payment, % at least"
          value={draft.plan_first_percent}
          min={20}
          max={90}
          onChange={(plan_first_percent) => change({ plan_first_percent })}
        />
        <Count
          label="All paid within, days"
          value={draft.plan_days}
          min={30}
          max={90}
          onChange={(plan_days) => change({ plan_days })}
        />
      </div>
    </Group>
  );
}

const STEPS = ["First reminder", "Second reminder", "Ask what’s wrong"];

function Reminders({ draft, change }: GroupProps) {
  return (
    <Group
      title="Reminders"
      note="Days after the due date. They stop as soon as the customer answers or Stripe shows a payment."
    >
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {STEPS.map((step, index) => (
          <Count
            key={step}
            label={step}
            value={draft.reminder_days[index] ?? 0}
            min={1}
            max={180}
            onChange={(days) =>
              change({
                reminder_days: draft.reminder_days.map((old, at) => (at === index ? days : old)),
              })
            }
          />
        ))}
        <Dollars
          label="Check in early above"
          cents={draft.early_check_above_cents}
          onChange={(early_check_above_cents) => change({ early_check_above_cents })}
        />
      </div>
      <div className="flex flex-wrap items-end gap-4">
        <Hour
          label="Send from"
          value={draft.sending_opens}
          onChange={(sending_opens) => change({ sending_opens })}
        />
        <Hour
          label="Until"
          value={draft.sending_closes}
          onChange={(sending_closes) => change({ sending_closes })}
        />
        <label className="flex min-h-10 items-center gap-2">
          <input
            type="checkbox"
            checked={draft.working_days_only}
            onChange={(event) => change({ working_days_only: event.target.checked })}
            className="size-4"
          />
          Only on working days
        </label>
      </div>
    </Group>
  );
}

function Sound({ draft, change }: GroupProps) {
  return (
    <Group title="How it sounds">
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Your agency’s name">
          <input
            required
            maxLength={120}
            value={draft.name}
            onChange={(event) => change({ name: event.target.value })}
            className={`${FIELD} w-full`}
          />
        </Field>
        <Field label="Tone">
          <select
            value={draft.tone}
            onChange={(event) => change({ tone: event.target.value as AgencySettings["tone"] })}
            className={`${FIELD} w-full`}
          >
            <option value="warm">Warm</option>
            <option value="neutral">Neutral</option>
            <option value="direct">Direct</option>
          </select>
        </Field>
        <Field label="Time zone">
          <select
            value={draft.timezone}
            onChange={(event) => change({ timezone: event.target.value })}
            className={`${FIELD} w-full`}
          >
            {Intl.supportedValuesOf("timeZone").map((zone) => (
              <option key={zone}>{zone}</option>
            ))}
          </select>
        </Field>
      </div>
    </Group>
  );
}

function Group({ title, note, children }: { title: string; note?: string; children: ReactNode }) {
  return (
    <Card className="space-y-4">
      <div>
        <h2 className="font-semibold">{title}</h2>
        {note && <p className="text-sm text-muted">{note}</p>}
      </div>
      {children}
    </Card>
  );
}

function Dollars({
  label,
  cents,
  onChange,
}: {
  label: string;
  cents: number;
  onChange: (cents: number) => void;
}) {
  return (
    <Field label={label}>
      <span className="flex items-center gap-2">
        $
        <input
          type="number"
          min={0}
          step={50}
          required
          value={cents / 100}
          onChange={(event) => onChange(Math.round(event.target.valueAsNumber * 100) || 0)}
          className={`${FIELD} w-32`}
        />
      </span>
    </Field>
  );
}

function Count({
  label,
  value,
  min,
  max,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  onChange: (count: number) => void;
}) {
  return (
    <Field label={label}>
      <input
        type="number"
        min={min}
        max={max}
        required
        value={value || ""}
        onChange={(event) => onChange(event.target.valueAsNumber || 0)}
        className={`${FIELD} w-full`}
      />
    </Field>
  );
}

const HOURS = Array.from({ length: 25 }, (_, hour) => hour);

function Hour({
  label,
  value,
  onChange,
}: {
  label: string;
  value: number;
  onChange: (hour: number) => void;
}) {
  return (
    <Field label={label}>
      <select
        value={value}
        onChange={(event) => onChange(Number(event.target.value))}
        className={`${FIELD} tabular-nums`}
      >
        {HOURS.map((hour) => (
          <option key={hour} value={hour}>
            {String(hour).padStart(2, "0")}:00
          </option>
        ))}
      </select>
    </Field>
  );
}
