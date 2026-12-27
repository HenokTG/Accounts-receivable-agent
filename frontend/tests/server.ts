/** Stands in for the API: a test says what each route answers, and can look at what was sent. */

type Route = `${"GET" | "POST" | "PUT" | "DELETE"} /api/${string}`;
type Answer = { status: number; body: unknown; after: Promise<void> };

const answers = new Map<string, Answer>();
export const sent: { route: string; body: unknown }[] = [];

export function answer(route: Route, body: unknown, status = 200) {
  answers.set(route, { status, body, after: Promise.resolve() });
}

/** The answer only comes once the test lets it through. */
export function answerLater(route: Route, body: unknown, status = 200): () => void {
  let letItThrough = () => {};
  const after = new Promise<void>((done) => {
    letItThrough = done;
  });
  answers.set(route, { status, body, after });
  return () => letItThrough();
}

export function forget() {
  answers.clear();
  sent.length = 0;
}

export const pretendServer: typeof fetch = async (input, init) => {
  const request = new Request(input, init);
  const route = `${request.method} ${new URL(request.url).pathname}`;
  const text = await request.text();
  if (request.method !== "GET") sent.push({ route, body: text ? JSON.parse(text) : null });
  const found = answers.get(route);
  if (!found)
    return Response.json({ detail: `The test has no answer for ${route}` }, { status: 500 });
  await found.after;
  if (found.status === 204) return new Response(null, { status: 204 });
  return Response.json(found.body, { status: found.status });
};
