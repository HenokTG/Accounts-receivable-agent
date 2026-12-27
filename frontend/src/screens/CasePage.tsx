import { Link, useParams } from "react-router";
import { type Shapes, useCase, useSession } from "../api/client";
import { DecisionCard } from "../components/DecisionCard";
import { Evidence } from "../components/Evidence";
import { InvoiceList } from "../components/InvoiceList";
import { Timeline } from "../components/Timeline";
import { BackLink, Card, CasePill, Loaded, More, Section } from "../components/ui";
import { plural, time } from "../format";

/** The whole story in order: emails, records, decisions and reasons. */
export function CasePage() {
  const { id = "" } = useParams();
  return <Loaded query={useCase(id)}>{(found) => <Story found={found} />}</Loaded>;
}

function Story({ found }: { found: Shapes["CaseDetail"] }) {
  return (
    <>
      <BackLink to="/cases">Cases</BackLink>
      <header className="mb-6">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-2xl font-semibold tracking-tight">{found.title}</h1>
          <CasePill state={found.state} />
        </div>
        <p className="mt-1 text-muted">
          <Link
            to={`/customers/${found.customer_id}`}
            className="font-medium text-accent-ink hover:underline"
          >
            {found.customer_name}
          </Link>
          {". "}
          {found.next_step}
        </p>
      </header>

      {found.question ? (
        <DecisionCard card={found} />
      ) : (
        hasFacts(found.facts) && (
          <Card>
            <h2 className="mb-3 font-semibold">What this is about</h2>
            <Evidence card={found} />
          </Card>
        )
      )}

      <Section title="The whole story">
        <Card>
          <Timeline items={found.timeline} />
        </Card>
      </Section>

      {found.invoices.length > 0 && (
        <Section title={found.invoices.length === 1 ? "The invoice" : "The invoices"}>
          <InvoiceList invoices={found.invoices} />
        </Section>
      )}

      <div className="mt-8">
        <Trace trace={found.trace} />
      </div>
    </>
  );
}

const hasFacts = (facts: Shapes["FactsView"]) =>
  facts.said.length > 0 ||
  facts.findings.length > 0 ||
  Boolean(facts.letter ?? facts.offer ?? facts.transfer ?? facts.draft);

/** For whoever wants to check the agent's work, or its bill. */
function Trace({ trace }: { trace: Shapes["Trace"] }) {
  const zone = useSession().data?.timezone ?? "UTC";
  const tokens = trace.tokens_in + trace.tokens_out;
  const cost = trace.model_calls
    ? `${plural(trace.model_calls, "AI call")}, ${tokens.toLocaleString("en-US")} tokens, $${trace.dollars.toFixed(4)}`
    : "no AI used";
  return (
    <More title={`How I worked on this: ${plural(trace.steps.length, "step")}, ${cost}`}>
      <ol className="space-y-2 text-sm">
        {trace.steps.map((step) => (
          <li key={`${step.at} ${step.title}`} className="grid grid-cols-[3.5rem_1fr] gap-x-3">
            <time dateTime={step.at} className="tabular-nums text-muted">
              {time(step.at, zone)}
            </time>
            <div className="min-w-0">
              <p className={step.is_work ? "" : "font-medium"}>
                {step.title}
                {step.seconds !== null && (
                  <span className="text-muted"> in {step.seconds.toFixed(1)} s</span>
                )}
                {step.attempts > 1 && (
                  <span className="text-warn"> after {step.attempts} tries</span>
                )}
              </p>
              {step.problem && <p className="text-warn">{step.problem}</p>}
              {step.calls.map((call) => (
                <p key={`${call.what} ${call.seconds}`} className="break-words text-muted">
                  {call.model}: {call.what}, {call.tokens_in + call.tokens_out} tokens
                  {call.looked_at.length > 0 && `. It looked at ${call.looked_at.join(", ")}`}
                </p>
              ))}
            </div>
          </li>
        ))}
      </ol>
    </More>
  );
}
