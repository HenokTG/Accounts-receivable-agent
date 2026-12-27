import { Link } from "react-router";
import { useCustomers } from "../api/client";
import { Empty, Loaded, PageTitle, Pill } from "../components/ui";
import { money, plural } from "../format";

export function Customers() {
  return (
    <>
      <PageTitle>Customers</PageTitle>
      <Loaded query={useCustomers()}>
        {(customers) =>
          customers.length === 0 ? (
            <Empty title="No customers yet">They appear with their first invoice in Stripe.</Empty>
          ) : (
            <ul className="divide-y divide-line rounded-2xl border border-line bg-surface">
              {customers.map((customer) => (
                <li key={customer.id}>
                  <Link
                    to={`/customers/${customer.id}`}
                    className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 px-4 py-3 hover:bg-sunken sm:px-5"
                  >
                    <span className="font-medium">{customer.name}</span>
                    <span className="text-right tabular-nums">
                      {customer.owed_cents > 0 ? money(customer.owed_cents) : "Nothing owed"}
                    </span>
                    <span className="text-sm text-muted">{customer.next_step}</span>
                    <span className="text-right">
                      {customer.days_late > 0 && (
                        <Pill tone="bad">{plural(customer.days_late, "day")} late</Pill>
                      )}
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )
        }
      </Loaded>
    </>
  );
}
