import type { Shapes } from "../api/client";
import { hours, money, shortDate } from "../format";
import { InvoicePill } from "./ui";

type Invoice = Shapes["InvoiceView"] & { next_step?: string };

/** Every invoice with its lines, and what the agent does about it next. */
export function InvoiceList({ invoices }: { invoices: Invoice[] }) {
  return (
    <ul className="divide-y divide-line rounded-2xl border border-line bg-surface">
      {invoices.map((invoice) => (
        <li key={invoice.id}>
          <details>
            <summary className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 px-4 py-3 hover:bg-sunken sm:px-5">
              <span>
                <span className="font-medium">{invoice.number}</span>{" "}
                <span className="text-muted">{invoice.description}</span>
              </span>
              <span className="text-right tabular-nums">
                {money(invoice.cents, invoice.currency)}
              </span>
              <span className="text-sm text-muted">
                {invoice.status === "open" && invoice.next_step
                  ? invoice.next_step
                  : `Due ${shortDate(invoice.due_on)}`}
              </span>
              <span className="text-right">
                <InvoicePill invoice={invoice} />
              </span>
            </summary>
            <Lines invoice={invoice} />
          </details>
        </li>
      ))}
    </ul>
  );
}

function Lines({ invoice }: { invoice: Invoice }) {
  const facts = [
    `Sent ${shortDate(invoice.issued_on)}, due ${shortDate(invoice.due_on)}`,
    invoice.paid_on && `paid ${shortDate(invoice.paid_on)}`,
    invoice.order_number && `order number ${invoice.order_number}`,
    invoice.replaces && `replaces ${invoice.replaces}`,
  ].filter(Boolean);
  const links = [
    { label: "Open the payment page", url: invoice.pay_url },
    { label: "Download the PDF", url: invoice.pdf_url },
  ];
  return (
    <div className="px-4 pb-4 text-sm sm:px-5">
      <table className="w-full">
        <tbody className="divide-y divide-line border-y border-line">
          {invoice.lines.map((line) => (
            <tr key={`${line.text} ${line.cents}`}>
              <th scope="row" className="py-1.5 text-left font-normal">
                {line.text}
                {line.hours !== null && line.rate_cents !== null && (
                  <span className="text-muted">
                    {" "}
                    ({hours(line.hours)} at {money(line.rate_cents, invoice.currency)})
                  </span>
                )}
              </th>
              <td className="py-1.5 pl-3 text-right tabular-nums">
                {money(line.cents, invoice.currency)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-2 text-muted">{facts.join(", ")}</p>
      <p className="mt-1 flex flex-wrap gap-4">
        {links.map(
          ({ label, url }) =>
            url && (
              <a
                key={label}
                href={url}
                target="_blank"
                rel="noreferrer"
                className="font-medium text-accent-ink hover:underline"
              >
                {label}
              </a>
            ),
        )}
      </p>
    </div>
  );
}
