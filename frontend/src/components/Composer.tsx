import { type FormEvent, useId, useState } from "react";
import { api, ask, type Shapes, useAction } from "../api/client";
import { Button, Card, FIELD } from "./ui";

/** Whatever the owner wants, in their own words. Nothing changes before they confirm it. */
export function Composer({ label, examples }: { label: string; examples: string[] }) {
  const [text, setText] = useState("");
  const id = useId();
  const propose = useAction(
    (wish: string) => ask(api.POST("/api/instructions", { body: { text: wish } })),
    () => null,
  );

  function send(event: FormEvent) {
    event.preventDefault();
    propose.mutate(text, { onSuccess: () => setText("") });
  }

  return (
    <div>
      <form onSubmit={send}>
        <label htmlFor={id} className="mb-1 block text-sm font-medium">
          {label}
        </label>
        <div className="flex flex-col gap-2 sm:flex-row">
          <input
            id={id}
            value={text}
            maxLength={500}
            onChange={(event) => setText(event.target.value)}
            className={`${FIELD} w-full`}
          />
          <Button
            type="submit"
            look="primary"
            busy={propose.isPending}
            disabled={text.trim().length < 3}
          >
            Ask
          </Button>
        </div>
      </form>
      <div className="mt-3 flex flex-wrap gap-2">
        {examples.map((example) => (
          <button
            key={example}
            type="button"
            onClick={() => setText(example)}
            className="rounded-full bg-sunken px-3 py-1 text-left text-sm text-muted hover:text-ink"
          >
            {example}
          </button>
        ))}
      </div>
    </div>
  );
}

export const isOpen = (one: Shapes["InstructionView"]) =>
  one.understood && !one.applied_at && !one.dismissed_at;

/** What the agent understood, shown back before anything changes. */
export function InstructionCard({ instruction }: { instruction: Shapes["InstructionView"] }) {
  const decide = useAction(
    (apply: boolean) =>
      ask(
        api.POST("/api/instructions/{instruction_id}/confirm", {
          params: { path: { instruction_id: instruction.id } },
          body: { apply },
        }),
      ),
    () => null,
  );
  return (
    <Card>
      <p className="text-sm text-muted">You wrote: “{instruction.text}”</p>
      <p className="mt-1 font-medium">{instruction.summary}</p>
      {isOpen(instruction) ? (
        <div className="mt-4 flex flex-wrap gap-2">
          <Button look="primary" busy={decide.isPending} onClick={() => decide.mutate(true)}>
            Yes, do that
          </Button>
          <Button disabled={decide.isPending} onClick={() => decide.mutate(false)}>
            No, forget it
          </Button>
        </div>
      ) : (
        instruction.understood && (
          <p className="mt-1 text-sm text-muted">
            {instruction.applied_at ? "Done" : "You decided against it"}
          </p>
        )
      )}
    </Card>
  );
}
