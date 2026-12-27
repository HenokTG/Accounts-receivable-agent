import { type FormEvent, useId, useState } from "react";
import { api, ask, useAction } from "../api/client";
import { Button, Card } from "../components/ui";

export function SignIn({ agencyName }: { agencyName: string }) {
  const [password, setPassword] = useState("");
  const id = useId();
  const signIn = useAction(
    () => ask(api.POST("/api/session", { body: { password } })),
    () => null,
  );

  function submit(event: FormEvent) {
    event.preventDefault();
    signIn.mutate(undefined);
  }

  return (
    <main className="flex min-h-dvh items-center justify-center p-4">
      <Card className="w-full max-w-sm">
        <h1 className="text-xl font-semibold">{agencyName}</h1>
        <p className="mt-1 text-muted">Sign in to see what the agent has been doing.</p>
        <form onSubmit={submit} className="mt-5">
          <label htmlFor={id} className="mb-1 block text-sm font-medium">
            Password
          </label>
          <input
            id={id}
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            className="mb-4 w-full rounded-lg border border-line bg-surface px-3 py-2"
          />
          <Button type="submit" look="primary" busy={signIn.isPending}>
            Sign in
          </Button>
        </form>
      </Card>
    </main>
  );
}
