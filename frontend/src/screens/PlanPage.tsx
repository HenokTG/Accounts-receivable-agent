import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "react-router";
import { api, ask, type Shapes, useAction } from "../api/client";
import { Payments } from "../components/Evidence";
import { Button, Card, Loaded, Pill } from "../components/ui";
import { money, plural, weekday } from "../format";

type Plan = Shapes["PlanPageView"];

/** The customer's own page: the payment plan they were offered, and the button that agrees to it. */
export function PlanPage() {
  const { token = "" } = useParams();
  const plan = useQuery({
    queryKey: ["plan", token],
    queryFn: () => ask(api.GET("/api/plans/{token}", { params: { path: { token } } })),
    // Stripe needs a moment to make the new invoices.
    refetchInterval: ({ state }) =>
      state.data?.agreed_on && !state.data.parts.length ? 2_000 : false,
  });
  return (
    <main className="mx-auto max-w-lg p-4 pt-8 sm:pt-16">
      <Loaded query={plan}>{(data) => <Offer token={token} plan={data} />}</Loaded>
    </main>
  );
}

function Offer({ token, plan }: { token: string; plan: Plan }) {
  const queries = useQueryClient();
  const agree = useAction(
    () =>
      ask(
        api.POST("/api/plans/{token}/accept", {
          params: { path: { token } },
          body: { offer_number: plan.offer_number },
        }),
      ),
    () => null,
  );
  const answer = "Just answer our email if you have a question or want to talk to a person.";
  return (
    <Card className="space-y-5">
      <header>
        <p className="text-muted">{plan.agency_name}</p>
        <h1 className="mt-1 text-2xl font-semibold tracking-tight">
          Payment plan for {plan.customer_name}
        </h1>
        <p className="mt-1 text-muted">
          Invoice {plan.invoice_number}, {plan.description}:{" "}
          {money(plan.total_cents, plan.currency)}
        </p>
      </header>
      {plan.agreed_on ? (
        <Agreed plan={plan} />
      ) : (
        <>
          <Payments payments={plan.offer.payments} />
          {plan.can_agree ? (
            <>
              <p className="text-sm">
                You’ll get one invoice for each payment, and invoice {plan.invoice_number} will be
                cancelled. If a payment is missed, the rest falls due at once.
              </p>
              <Button
                look="primary"
                busy={agree.isPending}
                onClick={() =>
                  agree.mutate(undefined, {
                    onError: () => queries.invalidateQueries({ queryKey: ["plan", token] }),
                  })
                }
              >
                Agree to {plural(plan.offer.payments.length, "payment")}
              </Button>
            </>
          ) : (
            <p className="rounded-xl bg-warn-soft px-4 py-3 text-warn">
              This offer isn’t open any more.
            </p>
          )}
        </>
      )}
      <p className="text-sm text-muted">{answer}</p>
    </Card>
  );
}

function Agreed({ plan }: { plan: Plan }) {
  return (
    <>
      <p role="status" className="rounded-xl bg-good-soft px-4 py-3 font-medium text-good">
        Thank you. You agreed on {weekday(plan.agreed_on ?? "")}.
      </p>
      {plan.parts.length === 0 ? (
        <p className="text-muted">Your new invoices will be here in a moment.</p>
      ) : (
        <ol className="divide-y divide-line rounded-xl border border-line">
          {plan.parts.map((part) => (
            <li key={part.number} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-3 py-3">
              <div className="flex-1">
                <p className="font-medium tabular-nums">{money(part.cents, plan.currency)}</p>
                <p className="text-sm text-muted">
                  {part.number}, due {weekday(part.due_on)}
                </p>
              </div>
              {part.paid ? (
                <Pill tone="good">Paid</Pill>
              ) : (
                part.pay_url && (
                  <a
                    href={part.pay_url}
                    className="inline-flex min-h-10 items-center rounded-lg bg-accent px-4 py-2 text-sm font-medium text-white hover:brightness-110"
                  >
                    Pay
                  </a>
                )
              )}
            </li>
          ))}
        </ol>
      )}
    </>
  );
}
