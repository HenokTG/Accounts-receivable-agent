import { type FormEvent, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { type Decision, type Shapes, useDecide } from "../api/client";
import { dayAndMonth, money, toCents, weekday } from "../format";
import { Evidence } from "./Evidence";
import { Icon } from "./icons";
import { Button, Card, FIELD, Field } from "./ui";

type Case = Shapes["CaseView"];
type Question = Shapes["QuestionView"];
type Choice = Shapes["ChoiceView"];

/** What the owner has seen of each case, even while its card is gone for a moment. */
const seen = new Map<string, number>();

/** One decision: the question, what it does for the goal, what it rests on, and the answers. */
export function DecisionCard({ card, linked = false }: { card: Case; linked?: boolean }) {
  const { question } = card;
  if (!question) return null;
  const about = [
    card.invoice_numbers.join(", "),
    card.held_cents > 0 && `${money(card.held_cents)} held up`,
  ];
  return (
    <Card className="space-y-3">
      <header>
        <p className="text-sm text-muted">
          <Link to={`/customers/${card.customer_id}`} className="font-medium hover:underline">
            {card.customer_name}
          </Link>
          {" · "}
          {about.filter(Boolean).join(" · ")}
        </p>
        <h3 className="mt-0.5 text-lg font-semibold">{question.title}</h3>
        <WhatIsNew key={card.version} card={card} />
        {question.why && <p className="mt-1 text-muted">{question.why}</p>}
      </header>
      {question.lift && <Lift lift={question.lift} />}
      <Evidence card={card} />
      <Answers key={question.asked_at} card={card} question={question} />
      <footer className="flex flex-wrap justify-between gap-x-4 gap-y-1 text-sm text-muted">
        {question.answer_by && <p>Answer due {weekday(question.answer_by)}</p>}
        {linked && (
          <Link
            to={`/cases/${card.id}`}
            className="ml-auto font-medium text-accent-ink hover:underline"
          >
            The whole story
          </Link>
        )}
      </footer>
    </Card>
  );
}

/** When a case moved on while the owner was looking at it, the card says what is new. */
function WhatIsNew({ card }: { card: Case }) {
  const [moved] = useState(() => {
    const before = seen.get(card.id);
    return before !== undefined && before !== card.version;
  });
  useEffect(() => {
    if (!seen.has(card.id)) seen.set(card.id, card.version);
  }, [card.id, card.version]);
  if (!moved) return null;
  return (
    <p role="status" className="mt-2 rounded-lg bg-warn-soft px-3 py-2 text-sm text-warn">
      <strong>New since you opened this:</strong> {card.latest}
    </p>
  );
}

function Lift({ lift }: { lift: Shapes["LiftView"] }) {
  const { before_percent, after_percent, goal_before_percent, goal_after_percent } = lift;
  if (goal_after_percent <= goal_before_percent) return null;
  return (
    <p className="flex items-start gap-2 rounded-xl bg-accent-soft px-3 py-2 text-sm text-accent-ink">
      <Icon name="up" className="mt-0.5 size-4" />
      <span>
        Saying yes lifts your goal’s chance from {goal_before_percent}% to{" "}
        <strong>{goal_after_percent}%</strong>
        <span className="hidden sm:inline">
          , and this payment’s from {before_percent}% to {after_percent}%
        </span>
      </span>
    </p>
  );
}

/** Seconds since this card was first on the screen: a click within a few isn’t a real check. */
function useSecondsLooked() {
  const since = useRef(Date.now());
  return () => Math.round((Date.now() - since.current) / 100) / 10;
}

function Answers({ card, question }: { card: Case; question: Question }) {
  const [open, setOpen] = useState<Choice | null>(null);
  const decide = useDecide(card, useSecondsLooked());
  const send = (decision: Decision) =>
    decide.mutate(decision, { onSuccess: () => seen.delete(card.id) });

  if (open) {
    return (
      <AnswerForm
        card={card}
        choice={open}
        busy={decide.isPending}
        onSend={send}
        onBack={() => setOpen(null)}
      />
    );
  }
  const odd = question.choices.length % 2 === 1;
  return (
    <div className="grid grid-cols-2 gap-2 sm:flex sm:flex-wrap">
      {question.choices.map((choice, index) => (
        <span key={choice.choice} className={odd && index === 0 ? "col-span-2 grid" : "grid"}>
          <Button
            look={index === 0 ? "primary" : "plain"}
            busy={decide.isPending && decide.variables.choice === choice.choice}
            disabled={decide.isPending}
            onClick={() =>
              choice.needs === "nothing" ? send({ choice: choice.choice }) : setOpen(choice)
            }
          >
            {choice.label}
          </Button>
        </span>
      ))}
    </div>
  );
}

type FormProps = {
  card: Case;
  choice: Choice;
  busy: boolean;
  onSend: (decision: Decision) => void;
  onBack: () => void;
};

/** Some answers need a little more: an amount, a date, a few words, or which invoices. */
function AnswerForm({ card, choice, busy, onSend, onBack }: FormProps) {
  const { facts } = card;
  const [text, setText] = useState(choice.needs === "draft" ? (facts.draft?.body ?? "") : "");
  const [amount, setAmount] = useState(facts.credit_cents ? String(facts.credit_cents / 100) : "");
  const [day, setDay] = useState("");
  const [chosen, setChosen] = useState<string[]>(() => bestMatch(card));
  const cents = toCents(amount);

  function decision(): Decision | null {
    switch (choice.needs) {
      case "amount":
        return cents ? { choice: choice.choice, cents, text: text.trim() } : null;
      case "day":
        return day ? { choice: choice.choice, day } : null;
      case "invoices":
        return chosen.length ? { choice: choice.choice, invoice_ids: chosen } : null;
      default:
        return text.trim() ? { choice: choice.choice, text: text.trim() } : null;
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const ready = decision();
    if (ready) onSend(ready);
  }

  return (
    <form onSubmit={submit} className="space-y-3 rounded-xl bg-sunken p-3">
      {(choice.needs === "text" || choice.needs === "draft") && (
        <Field
          label={choice.needs === "text" ? `Your words to ${card.customer_name}` : "Your version"}
        >
          <textarea
            rows={choice.needs === "text" ? 4 : 10}
            required
            value={text}
            onChange={(event) => setText(event.target.value)}
            className={`${FIELD} w-full`}
          />
        </Field>
      )}
      {choice.needs === "address" && (
        <Field label="Email address">
          <input
            type="email"
            required
            value={text}
            onChange={(event) => setText(event.target.value)}
            className={`${FIELD} w-full`}
          />
        </Field>
      )}
      {choice.needs === "amount" && (
        <Field label={`Credit on ${card.invoice_numbers[0] ?? "this invoice"}, in dollars`}>
          <input
            inputMode="decimal"
            required
            value={amount}
            onChange={(event) => setAmount(event.target.value)}
            className={`${FIELD} w-40`}
          />
        </Field>
      )}
      {choice.needs === "day" && (
        <Field label="The next payment is due on">
          <input
            type="date"
            required
            value={day}
            onChange={(event) => setDay(event.target.value)}
            className={FIELD}
          />
        </Field>
      )}
      {choice.needs === "invoices" && (
        <InvoicePicker card={card} chosen={chosen} onChange={setChosen} />
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" look="primary" busy={busy} disabled={!decision()}>
          {choice.label}
        </Button>
        <Button disabled={busy} onClick={onBack}>
          Back
        </Button>
      </div>
    </form>
  );
}

/** An invoice that is owed exactly what arrived is the obvious one to start with. */
function bestMatch(card: Case): string[] {
  const exact = card.invoices.filter((one) => one.owed_cents === card.facts.transfer?.cents);
  return exact.length === 1 && exact[0] ? [exact[0].id] : [];
}

function InvoicePicker({
  card,
  chosen,
  onChange,
}: {
  card: Case;
  chosen: string[];
  onChange: (ids: string[]) => void;
}) {
  const total = card.invoices
    .filter((invoice) => chosen.includes(invoice.id))
    .reduce((sum, invoice) => sum + invoice.owed_cents, 0);
  return (
    <fieldset>
      <legend className="mb-1 text-sm font-medium">Which invoices is it for?</legend>
      <div className="space-y-1">
        {card.invoices.map((invoice) => (
          <label key={invoice.id} className="flex min-h-10 items-center gap-3">
            <input
              type="checkbox"
              checked={chosen.includes(invoice.id)}
              onChange={(event) =>
                onChange(
                  event.target.checked
                    ? [...chosen, invoice.id]
                    : chosen.filter((id) => id !== invoice.id),
                )
              }
              className="size-4"
            />
            <span className="flex-1">
              {invoice.number} <span className="text-muted">due {dayAndMonth(invoice.due_on)}</span>
            </span>
            <span className="tabular-nums">{money(invoice.owed_cents)}</span>
          </label>
        ))}
      </div>
      <p className="mt-1 text-sm text-muted">
        Chosen: {money(total)} of {money(card.facts.transfer?.cents ?? 0)}
      </p>
    </fieldset>
  );
}
