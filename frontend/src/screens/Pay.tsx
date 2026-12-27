import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "react-router";
import { api, ask } from "../api/client";
import { Button, Card, Loaded } from "../components/ui";
import { money } from "../format";

/** A pretend payment page, used only when there is no real Stripe key. */
export function Pay() {
  const { id = "" } = useParams();
  const params = { path: { external_id: id } };
  const queries = useQueryClient();
  const invoice = useQuery({
    queryKey: ["pay", id],
    queryFn: () => ask(api.GET("/api/pay/{external_id}", { params })),
  });
  const pay = useMutation({
    mutationFn: () => ask(api.POST("/api/pay/{external_id}", { params })),
    onSettled: () => queries.invalidateQueries({ queryKey: ["pay", id] }),
  });
  return (
    <main className="mx-auto max-w-md p-4 pt-12">
      <Loaded query={invoice}>
        {(data) => (
          <Card>
            <p className="text-muted">{data.agency_name}</p>
            <h1 className="mt-1 text-4xl font-semibold tracking-tight">
              {money(data.outstanding_cents, data.currency)}
            </h1>
            <p className="mt-3">
              Invoice {data.number} for {data.customer_name}
            </p>
            <p className="text-muted">{data.description}</p>
            {data.order_number && (
              <p className="text-muted">Your order number: {data.order_number}</p>
            )}
            <div className="mt-6">
              {data.paid ? (
                <p className="rounded-xl bg-good-soft px-4 py-3 font-medium text-good">
                  Paid. Thank you.
                </p>
              ) : data.void ? (
                <p className="rounded-xl bg-warn-soft px-4 py-3 text-warn">
                  A corrected invoice has replaced this one. Please use the link in the latest
                  email.
                </p>
              ) : (
                <Button look="primary" busy={pay.isPending} onClick={() => pay.mutate()}>
                  Pay {money(data.outstanding_cents, data.currency)}
                </Button>
              )}
              {pay.error && <p className="mt-3 text-bad">{pay.error.message}</p>}
            </div>
            <p className="mt-6 text-sm text-muted">
              This is a pretend payment page. It needs no card and moves no money.
            </p>
          </Card>
        )}
      </Loaded>
    </main>
  );
}
