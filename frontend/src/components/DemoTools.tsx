import { useState } from "react";
import { Link } from "react-router";
import { api, ask, type Shapes, useAction, useDemo } from "../api/client";
import { useToast } from "./Toast";
import { Button } from "./ui";

export const useStartDemo = () =>
  useAction(
    () => ask(api.POST("/api/demo/start")),
    () => "It’s Monday morning at Fernhill Studio.",
  );

/** The strip at the top that plays five weeks at a small agency in a few minutes. */
export function DemoTools({ session }: { session: Shapes["SessionView"] }) {
  const demo = useDemo().data;
  const start = useStartDemo();
  const play = useAction(
    (_scene: string) => ask(api.POST("/api/demo/next")),
    () => null,
  );
  const move = useAction(
    (days: number) => ask(api.POST("/api/demo/clock", { body: { days } })),
    () => "The clock moved forward.",
  );
  const [open] = useState(() => window.innerWidth >= 1024); // on a phone they would fill the screen
  if (!demo?.started) return null;
  const { next } = demo;
  const busy = start.isPending || play.isPending || move.isPending;
  return (
    <details className="border-b border-line bg-sunken text-sm" open={open}>
      <summary className="px-4 py-2 font-medium sm:px-6 lg:px-10">
        Demo: a week at Fernhill Studio{" "}
        <span className="font-normal text-muted">
          (scene {demo.step} of {demo.scenes.length})
        </span>
      </summary>
      <div className="space-y-3 px-4 pb-3 sm:px-6 lg:px-10">
        <div className="flex flex-wrap items-center gap-2">
          {next && (
            <Button
              look="primary"
              busy={play.isPending}
              disabled={busy}
              onClick={() => play.mutate(next.title)}
            >
              Play {next.title}
            </Button>
          )}
          <Button busy={move.isPending} disabled={busy} onClick={() => move.mutate(1)}>
            Next day
          </Button>
          <Button busy={move.isPending} disabled={busy} onClick={() => move.mutate(7)}>
            Next week
          </Button>
          <Button busy={start.isPending} disabled={busy} onClick={() => start.mutate(undefined)}>
            Start again
          </Button>
          {!demo.real_inbox && (
            <Link
              to="/customer-side"
              className="px-2 py-2 font-medium text-accent-ink hover:underline"
            >
              Play a customer yourself
            </Link>
          )}
        </div>
        {demo.real_inbox && next && next.writes.length > 0 && <ToSend lines={next.writes} />}
        <p className="text-muted">{explain(session)}</p>
      </div>
    </details>
  );
}

/** With a real inbox nobody pretends to be the customer, so somebody has to send the answers. */
function ToSend({ lines }: { lines: Shapes["LineToWrite"][] }) {
  const toast = useToast();
  return (
    <div className="rounded-xl border border-line bg-surface p-3">
      <p className="font-medium">
        First, answer the agent’s emails from the customers’ real inbox:
      </p>
      <ul className="mt-2 space-y-2">
        {lines.map((line) => (
          <li key={line.customer_name} className="flex flex-wrap items-center gap-2">
            <Button
              onClick={() =>
                navigator.clipboard.writeText(line.text).then(
                  () => toast(`Copied. Paste it as your answer for ${line.customer_name}.`),
                  () => toast("The browser didn’t allow copying. Select the text instead.", "bad"),
                )
              }
            >
              Copy
            </Button>
            <p className="min-w-0 flex-1 basis-64">
              <span className="font-medium">{line.customer_name}:</span> {line.text}
            </p>
          </li>
        ))}
      </ul>
    </div>
  );
}

const OUTSIDE = 4; // Stripe, AgentMail, Gemini and Harvest

function explain({ stand_ins, clock_moved }: Shapes["SessionView"]): string {
  const clock = clock_moved ? " The agent’s clock runs ahead of the real one." : "";
  if (stand_ins.length === OUTSIDE) {
    return `Nothing here is connected to a real service, so no email is sent and no money moves.${clock}`;
  }
  if (stand_ins.length === 0) {
    return `Connected to Stripe in test mode, AgentMail, Gemini and Harvest.${clock}`;
  }
  return `Simulated here: ${new Intl.ListFormat("en").format(stand_ins)}. The rest is real.${clock}`;
}
