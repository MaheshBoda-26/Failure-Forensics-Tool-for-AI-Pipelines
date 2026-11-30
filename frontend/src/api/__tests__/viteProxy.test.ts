// @vitest-environment node

import { expect, it } from "vitest";
import config from "../../../vite.config";

it("proxies runtime status to the same FastAPI backend as trace requests", () => {
  const proxy = config.server?.proxy;
  expect(proxy?.["/runtime"]).toBeDefined();
  expect(proxy?.["/runtime"]).toBe(proxy?.["/traces"]);
});
