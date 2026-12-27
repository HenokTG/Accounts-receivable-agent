import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import createClient from "openapi-fetch";
import { useToast } from "../components/Toast";
import { plural } from "../format";
import type { components, paths } from "./schema";

export type Shapes = components["schemas"];

/** Every path, parameter and answer is checked against the types generated from the server. */
export const api = createClient<paths>({ baseUrl: window.location.origin });

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

type Answer<T> = { data?: T; error?: unknown; response: Response };

export async function ask<T>(call: Promise<Answer<T>>): Promise<T> {
  let answer: Answer<T>;
  try {
    answer = await call;
  } catch {
    throw new ApiError("I can’t reach the server. Check that it’s running.", 0);
  }
  if (!answer.response.ok) throw new ApiError(reason(answer.error), answer.response.status);
  return answer.data as T;
}

function reason(error: unknown): string {
  const detail = (error as { detail?: unknown } | undefined)?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const first = (detail[0] as { msg?: string } | undefined)?.msg;
    if (first) return first.replace(/^Value error, /, "");
  }
  return "Something went wrong. Please try again.";
}

const CALM = 15_000; // the agent also works on its own, so screens keep up
const BUSY = 2_000;
let busyUntil = 0;

/** Right after somebody acts, the agent goes on with the work, so look more often for a while. */
export function expectNews(seconds = 20) {
  busyUntil = Date.now() + seconds * 1000;
}

const soon = () => (Date.now() < busyUntil ? BUSY : CALM);

export const useSession = () =>
  useQuery({
    queryKey: ["session"],
    queryFn: () => ask(api.GET("/api/session")),
    refetchInterval: 60_000,
  });

export const useToday = () =>
  useQuery({
    queryKey: ["today"],
    queryFn: () => ask(api.GET("/api/today")),
    refetchInterval: soon,
  });

export const useCases = () =>
  useQuery({
    queryKey: ["cases"],
    queryFn: () => ask(api.GET("/api/cases")),
    refetchInterval: soon,
  });

export const useCase = (id: string) =>
  useQuery({
    queryKey: ["cases", id],
    queryFn: () => ask(api.GET("/api/cases/{case_id}", { params: { path: { case_id: id } } })),
    refetchInterval: soon,
  });

export const useCustomers = () =>
  useQuery({
    queryKey: ["customers"],
    queryFn: () => ask(api.GET("/api/customers")),
    refetchInterval: soon,
  });

export const useCustomer = (id: string) =>
  useQuery({
    queryKey: ["customers", id],
    queryFn: () =>
      ask(api.GET("/api/customers/{customer_id}", { params: { path: { customer_id: id } } })),
    refetchInterval: soon,
  });

export const useInstructions = () =>
  useQuery({
    queryKey: ["instructions"],
    queryFn: () => ask(api.GET("/api/instructions")),
  });

export const useSettings = () =>
  useQuery({
    queryKey: ["settings"],
    queryFn: () => ask(api.GET("/api/settings")),
    refetchOnWindowFocus: false, // it would undo what someone is typing
  });

export const useDemo = () =>
  useQuery({
    queryKey: ["demo"],
    queryFn: () => ask(api.GET("/api/demo")),
  });

export const useConversations = () =>
  useQuery({
    queryKey: ["conversations"],
    queryFn: () => ask(api.GET("/api/demo/conversations")),
    refetchInterval: soon,
  });

/** Do something, say how it went, and refresh every screen, since one action touches many. */
export function useAction<Input, Output>(
  run: (input: Input) => Promise<Output>,
  say: (output: Output) => string | null,
) {
  const queries = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: run,
    onSuccess: (output) => {
      expectNews();
      toast(say(output)); // also clears the message of an earlier failure
    },
    onError: (error) => toast(error.message, "bad"),
    onSettled: () => queries.invalidateQueries(),
  });
}

export type Decision = Partial<Shapes["DecisionBody"]> & Pick<Shapes["DecisionBody"], "choice">;

/** The question disappears at once. If the case has moved on in the meantime, it comes back. */
export function useDecide(card: Shapes["CaseView"], seconds: () => number) {
  const queries = useQueryClient();
  const toast = useToast();
  const today = ["today"];
  const page = ["cases", card.id];
  return useMutation({
    mutationFn: (decision: Decision) =>
      ask(
        api.POST("/api/cases/{case_id}/decisions", {
          params: { path: { case_id: card.id } },
          body: { version: card.version, seconds: seconds(), text: "", ...decision },
        }),
      ),
    onMutate: async () => {
      await Promise.all([
        queries.cancelQueries({ queryKey: today }),
        queries.cancelQueries({ queryKey: page }),
      ]);
      const before = {
        today: queries.getQueryData<Shapes["TodayView"]>(today),
        page: queries.getQueryData<Shapes["CaseDetail"]>(page),
      };
      if (before.today) {
        const decisions = before.today.decisions.filter((one) => one.id !== card.id);
        queries.setQueryData(today, { ...before.today, decisions });
      }
      if (before.page) {
        queries.setQueryData(page, { ...before.page, question: null, state: "agent" });
      }
      return before;
    },
    onSuccess: (_, { choice }) => {
      expectNews();
      const label = card.question?.choices.find((one) => one.choice === choice)?.label;
      toast(label ? `Done: ${label}` : "Done");
    },
    onError: (error, _, before) => {
      if (before?.today) queries.setQueryData(today, before.today);
      if (before?.page) queries.setQueryData(page, before.page);
      toast(error.message, "bad");
    },
    onSettled: () => queries.invalidateQueries(),
  });
}

export function useSignOut() {
  return useAction(
    () => ask(api.DELETE("/api/session")),
    () => null,
  );
}

export function useRunAgent() {
  return useAction(
    () => ask(api.POST("/api/runs")),
    ({ counts, problems }) => problems[0] ?? describeRun(counts),
  );
}

export function describeRun(counts: Record<string, number>): string {
  const done = [
    counts.emails && plural(counts.emails, "new email"),
    counts.payments && plural(counts.payments, "new payment"),
    counts.work && plural(counts.work, "piece of work", "pieces of work"),
  ].filter(Boolean);
  return done.length ? `Done: ${done.join(", ")}.` : "Checked everything. Nothing to do right now.";
}
