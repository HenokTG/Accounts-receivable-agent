import { Link } from "react-router";
import { type Shapes, useCases } from "../api/client";
import { CasePill, Empty, Loaded, More, PageTitle } from "../components/ui";
import { money, plural } from "../format";

type Case = Shapes["CaseSummary"];

export function Cases() {
  return (
    <>
      <PageTitle note="One case for each problem between an invoice and its money.">
        Cases
      </PageTitle>
      <Loaded query={useCases()}>
        {(cases) => {
          const open = cases.filter((one) => one.state !== "closed");
          const closed = cases.filter((one) => one.state === "closed");
          return (
            <>
              {open.length > 0 ? (
                <CaseList cases={open} />
              ) : (
                <Empty title="No open cases">Every invoice is on its way.</Empty>
              )}
              {closed.length > 0 && (
                <div className="mt-8">
                  <More title={plural(closed.length, "closed case")}>
                    <CaseList cases={closed} />
                  </More>
                </div>
              )}
            </>
          );
        }}
      </Loaded>
    </>
  );
}

export function CaseList({ cases, named = true }: { cases: Case[]; named?: boolean }) {
  return (
    <ul className="divide-y divide-line rounded-2xl border border-line bg-surface">
      {cases.map((one) => (
        <li key={one.id}>
          <Link
            to={`/cases/${one.id}`}
            className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 px-4 py-3 hover:bg-sunken sm:px-5"
          >
            <span className="font-medium">
              {named && !one.title.includes(one.customer_name) && `${one.customer_name}: `}
              {one.title}
            </span>
            <span className="text-right tabular-nums">
              {one.state !== "closed" && one.held_cents > 0 && money(one.held_cents)}
            </span>
            <span className="text-sm text-muted">{one.next_step}</span>
            <span className="text-right">
              <CasePill state={one.state} />
            </span>
          </Link>
        </li>
      ))}
    </ul>
  );
}
