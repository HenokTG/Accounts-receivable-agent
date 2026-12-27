import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";
import { forget, pretendServer } from "./server";

// The API client takes hold of fetch when it loads, so the pretend server has to be here first.
globalThis.fetch = pretendServer;

afterEach(() => {
  cleanup();
  forget();
});
