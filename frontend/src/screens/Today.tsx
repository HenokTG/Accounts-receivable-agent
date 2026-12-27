import { type FormEvent, type ReactNode, useState } from "react";
import { Link } from "react-router";
import {
  api,
  ask,
  type Shapes,
  useAction,
  useInstructions,
  useSession,
  useToday,
} from "../api/client";
import { Composer, InstructionCard, isOpen } from "../components/Composer";
import { DecisionCard } from "../components/DecisionCard";
import { useStartDemo } from "../components/DemoTools";
import { Timeline } from "../components/Timeline";
import {
  Alert,
  Button,
  Card,
  Empty,
  FIELD,
  Field,
  Loaded,
  More,
  PageTitle,
  Section,
} from "../components/ui";
import { ago, longDay, money, plural, toCents, weekday } from "../format";

type TodayView = Shapes["TodayView"];
type Goal = Shapes["GoalView"];

export function Today() {
  return (
    <Loaded query={useToday()}>
      {(data) => (data.has_invoices ? <Desk data={data} /> : <Welcome />)}
    </Loaded>
  );
}

function Welcome() {
  const start = useStartDemo();
  return (
    <Empty title="No invoices yet">
      <p>
        The agent finds out why an invoice is late, and then solves it: a missing order number, a
        question about the hours, or a customer who needs more time. See it work through a week at a
        made-up agency.
      </p>
      <div className="mt-5">
        <Button look="primary" busy={start.isPending} onClick={() => start.mutate(undefined)}>
          Start the demo
        </Button>
      </div>
    </Empty>
  );
}

function Desk({ data }: { data: TodayView }) {
  const { goal, decisions, waiting_for_you } = data;
  return (
    <>
      <PageTitle>Today</PageTitle>
      <Troubles data={data} />

      <div className="grid gap-4 lg:grid-cols-[1fr_16rem]">
        {goal ? <GoalCard goal={goal} /> : <NoGoal />}
        <Totals data={data} />
      </div>

      <Section
        title="Waiting for you"
        note={
          decisions.length > 0 &&
          [
            plural(waiting_for_you.count, "decision"),
            waiting_for_you.cents > 0 && `${money(waiting_for_you.cents)} held up`,
          ]
            .filter(Boolean)
            .join(", ")
        }
      >
        {decisions.length > 0 ? (
          <div className="space-y-4">
            {decisions.map((card) => (
              <DecisionCard key={card.id} card={card} linked />
            ))}
          </div>
        ) : (
          <Empty title="Nothing needs you right now" />
        )}
      </Section>

      {goal?.approved && !goal.reached && goal.plan.length > 0 && (
        <Section title="What I’m working on for this goal">
          <Card>
            <Plan goal={goal} />
          </Card>
        </Section>
      )}

      {data.trust_offers.map((area) => (
        <TrustOffer key={area.area} area={area} />
      ))}

      <News data={data} />
    </>
  );
}

/** Whatever stands in the agent's way. Nothing at all on a normal day. */
function Troubles({ data }: { data: TodayView }) {
  return (
    <>
      {data.paused && (
        <Alert>
          The agent is paused, so it won’t write to anybody.{" "}
          <Link to="/settings" className="font-medium underline">
            Start it again in the settings
          </Link>
        </Alert>
      )}
      {data.alarms.map((alarm) => (
        <Alert key={alarm}>{alarm}</Alert>
      ))}
      {data.last_run?.problems && (
        <Alert>{data.last_run.problems}. The next run will try again.</Alert>
      )}
    </>
  );
}

function Totals({ data }: { data: TodayView }) {
  const late = `${plural(data.late.count, "invoice")}`;
  return (
    <dl className="grid grid-cols-2 gap-4 self-start rounded-2xl border border-line bg-surface p-4 sm:p-6 lg:grid-cols-1">
      <Figure name="Late" note={late}>
        {money(data.late.cents)}
      </Figure>
      <Figure name="All open invoices" note={plural(data.open.count, "invoice")}>
        {money(data.open.cents)}
      </Figure>
    </dl>
  );
}

function Figure({ name, note, children }: { name: string; note: string; children: ReactNode }) {
  return (
    <div>
      <dt className="text-sm text-muted">{name}</dt>
      <dd className="text-2xl font-semibold tracking-tight">{children}</dd>
      <dd className="text-sm text-muted">{note}</dd>
    </div>
  );
}

// The cash goal

function GoalCard({ goal }: { goal: Goal }) {
  const params = { path: { goal_id: goal.id } };
  const approve = useAction(
    () => ask(api.POST("/api/goals/{goal_id}/approve", { params })),
    () => "I’ve started. You’ll only hear from me when I need a decision.",
  );
  const forget = useAction(
    () => ask(api.DELETE("/api/goals/{goal_id}", { params })),
    () => "The goal is gone.",
  );
  return (
    <Card>
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 className="text-muted">
            {goal.approved ? "Your cash goal" : "My plan for your cash goal"}
          </h2>
          {goal.reached ? (
            <p className="mt-1 text-2xl font-semibold tracking-tight">
              You have the {money(goal.cents)}
            </p>
          ) : (
            <p className="mt-1">
              <span className="text-5xl font-semibold tracking-tight">{goal.percent}%</span>{" "}
              <span className="text-lg">chance of reaching {money(goal.cents)}</span>
            </p>
          )}
        </div>
        {goal.approved && (
          <Button look="quiet" busy={forget.isPending} onClick={() => forget.mutate(undefined)}>
            Remove
          </Button>
        )}
      </div>
      <Progress goal={goal} />
      {!goal.reached && (
        <p className="mt-3 text-sm text-muted">
          You need it on {weekday(goal.needed_on)}. Stripe takes about two working days to pay out,
          so I aim for {weekday(goal.collect_by)}.
        </p>
      )}
      {goal.warning && (
        <p className="mt-3 rounded-xl bg-warn-soft px-3 py-2 text-sm text-warn">{goal.warning}</p>
      )}
      {!goal.approved && (
        <div className="mt-4 border-t border-line pt-4">
          <Plan goal={goal} />
          <div className="mt-4 flex flex-wrap gap-2">
            <Button
              look="primary"
              busy={approve.isPending}
              onClick={() => approve.mutate(undefined)}
            >
              Start this plan
            </Button>
            <Button disabled={forget.isPending} onClick={() => forget.mutate(undefined)}>
              Forget it
            </Button>
          </div>
        </div>
      )}
    </Card>
  );
}

function Progress({ goal }: { goal: Goal }) {
  const share = Math.min(goal.paid_cents / goal.cents, 1) * 100;
  return (
    <div className="mt-4">
      <meter className="sr-only" min={0} max={goal.cents} value={goal.paid_cents}>
        {money(goal.paid_cents)} of {money(goal.cents)}
      </meter>
      <div aria-hidden="true" className="h-3 overflow-hidden rounded bg-sunken">
        <div
          className="h-full rounded-r bg-mark transition-[width] duration-500 motion-reduce:transition-none"
          style={{ width: `${share}%` }}
        />
      </div>
      <p className="mt-1.5 flex justify-between gap-4 text-sm">
        <span>Paid so far: {money(goal.paid_cents)}</span>
        {!goal.reached && <span>Still needed: {money(goal.still_needed_cents)}</span>}
      </p>
    </div>
  );
}

/** Who could pay in time, how likely that is, and why. */
function Plan({ goal }: { goal: Goal }) {
  return (
    <>
      <table className="w-full text-sm">
        <thead className="text-left text-muted">
          <tr>
            <th className="pb-2 font-normal">Customer</th>
            <th className="hidden pb-2 pl-3 font-normal sm:table-cell">What comes next</th>
            <th className="pb-2 pl-3 text-right font-normal">Amount</th>
            <th className="whitespace-nowrap pb-2 pl-3 text-right font-normal">In time</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line border-y border-line align-top">
          {goal.plan.map((line) => (
            <tr key={line.customer_id}>
              <th scope="row" className="py-2 text-left font-medium">
                <Link to={`/customers/${line.customer_id}`} className="hover:underline">
                  {line.customer_name}
                </Link>
                <span className="block font-normal text-muted sm:hidden">{line.next_step}</span>
              </th>
              <td className="hidden py-2 pl-3 text-muted sm:table-cell">{line.next_step}</td>
              <td className="py-2 pl-3 text-right tabular-nums">{money(line.cents)}</td>
              <td className="py-2 pl-3 text-right tabular-nums">{line.percent}%</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="mt-3">
        <More title="Where these chances come from">
          <ul className="space-y-1 text-sm">
            {goal.plan.map((line) => (
              <li key={line.customer_id}>
                <strong>
                  {line.customer_name}, {line.percent}%:
                </strong>{" "}
                {line.because}
              </li>
            ))}
          </ul>
          <p className="mt-3 text-sm text-muted">
            These are estimates. I add up every combination of payments that would be enough, and
            each week I correct the numbers with what customers really did.
          </p>
        </More>
      </div>
    </>
  );
}

function NoGoal() {
  const open = useInstructions().data?.filter(isOpen) ?? [];
  return (
    <Card className="space-y-4">
      <Composer
        label="Do you need money by a certain day?"
        examples={["I need $12,000 for payroll next Wednesday"]}
      />
      {open.map((instruction) => (
        <InstructionCard key={instruction.id} instruction={instruction} />
      ))}
      <More title="Fill in a form instead">
        <GoalForm />
      </More>
    </Card>
  );
}

function GoalForm() {
  const [amount, setAmount] = useState("");
  const [day, setDay] = useState("");
  const cents = toCents(amount);
  const suggest = useAction(
    (body: Shapes["NewGoal"]) => ask(api.POST("/api/goals", { body })),
    () => null,
  );
  function submit(event: FormEvent) {
    event.preventDefault();
    if (cents) suggest.mutate({ cents, needed_on: day });
  }
  return (
    <form onSubmit={submit} className="flex flex-wrap items-end gap-3">
      <Field label="Amount in dollars">
        <input
          inputMode="decimal"
          required
          value={amount}
          onChange={(event) => setAmount(event.target.value)}
          className={`${FIELD} w-36`}
        />
      </Field>
      <Field label="Needed on">
        <input
          type="date"
          required
          value={day}
          onChange={(event) => setDay(event.target.value)}
          className={FIELD}
        />
      </Field>
      <Button type="submit" busy={suggest.isPending} disabled={!cents || !day}>
        Suggest a plan
      </Button>
    </form>
  );
}

// Trust and news

function TrustOffer({ area }: { area: Shapes["AreaView"] }) {
  const accept = useAction(
    async () => {
      const { settings } = await ask(api.GET("/api/settings"));
      const trust = { ...settings.trust, [area.area]: area.highest };
      return ask(api.PUT("/api/settings", { body: { ...settings, trust } }));
    },
    () => "Thank you. You can change this in the settings at any time.",
  );
  return (
    <Card className="mt-8 flex flex-wrap items-center justify-between gap-4">
      <p className="max-w-prose">
        You’ve approved my last {area.approvals} {area.name} without a change.{" "}
        {area.highest === 3
          ? "Shall I send them without asking?"
          : "Shall I go ahead within your limits?"}
      </p>
      <Button busy={accept.isPending} onClick={() => accept.mutate(undefined)}>
        Yes, go ahead
      </Button>
    </Card>
  );
}

const FIRST_FEW = 8;

function News({ data }: { data: TodayView }) {
  const [all, setAll] = useState(false);
  const zone = useSession().data?.timezone ?? "UTC";
  const seen = useAction(
    () => ask(api.POST("/api/today/seen")),
    () => null,
  );
  return (
    <Section
      title="Since you last looked"
      note={data.last_run && `I last checked ${ago(data.last_run.started_at)}`}
      action={
        data.news.length > 0 && (
          <Button look="quiet" busy={seen.isPending} onClick={() => seen.mutate(undefined)}>
            Mark all as read
          </Button>
        )
      }
    >
      {data.news.length > 0 ? (
        <Card>
          <Timeline items={all ? data.news : data.news.slice(0, FIRST_FEW)} linked />
          {!all && data.news.length > FIRST_FEW && (
            <div className="mt-4 border-t border-line pt-3">
              <Button look="quiet" onClick={() => setAll(true)}>
                Show {data.news.length - FIRST_FEW} more
              </Button>
            </div>
          )}
        </Card>
      ) : (
        <Empty title="Nothing new">
          {data.seen_until && `You’re up to date since ${longDay(data.seen_until, zone)}.`}
        </Empty>
      )}
    </Section>
  );
}
