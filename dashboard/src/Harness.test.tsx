import { cleanup, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "./App";
import { api, type Run, type Step } from "./api";
import { Refusal, claim, history, policy, stubApi, summary } from "./testing";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function renderAt(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  );
}

const run: Run = {
  run_id: "run-1",
  cap: 5,
  started_at: "2026-12-04T20:15:00+00:00",
  finished_at: null,
  summary: null,
  todos: [
    { content: "Work CLM-1001", status: "done" },
    { content: "Work CLM-1002", status: "in_progress" },
    { content: "Work CLM-1003", status: "left_for_handler" },
    { content: "Write the summary", status: "to_do" },
  ],
};

it("says when there's no run yet", async () => {
  stubApi({ "GET /api/claims": [summary] });
  renderAt("/");
  expect(await screen.findByText(/No run yet/)).toBeDefined();
});

it("shows the current run's to-do list", async () => {
  stubApi({ "GET /api/claims": [summary], "GET /api/runs/latest": run });
  renderAt("/");
  const list = await screen.findByRole("list", { name: "To-do list" });
  const items = within(list).getAllByRole("listitem");
  expect(items.map((item) => item.textContent)).toEqual([
    "DoneWork CLM-1001",
    "In progressWork CLM-1002",
    "Left for a handlerWork CLM-1003",
    "To doWrite the summary",
  ]);
  expect(within(items[0]).getByText("Done").className).toBe("chip todo-done");
  expect(screen.getByText(/capped at/).textContent).toContain("Running now.");
  expect(screen.queryByRole("heading", { name: "Summary" })).toBeNull();
});

it("shows a finished run's summary", async () => {
  stubApi({
    "GET /api/claims": [summary],
    "GET /api/runs/latest": {
      ...run,
      cap: 1,
      finished_at: "2026-12-04T20:20:00+00:00",
      summary: "Worked 1 claim: 1 approve.",
    },
  });
  renderAt("/");
  expect(await screen.findByText("Worked 1 claim: 1 approve.")).toBeDefined();
  expect(screen.getByRole("heading", { name: "Summary" })).toBeDefined();
  const line = screen.getByText(/capped at/).textContent;
  expect(line).toContain("1 claim.");
  expect(line).toContain("Finished Dec 4, 2026");
});

it("says when the agent is still planning a run", async () => {
  stubApi({
    "GET /api/claims": [summary],
    "GET /api/runs/latest": { ...run, todos: [] },
  });
  renderAt("/");
  expect(
    await screen.findByText("The agent is planning the run."),
  ).toBeDefined();
});

it("shows an error loading the run", async () => {
  stubApi({
    "GET /api/claims": [summary],
    "GET /api/runs/latest": new Refusal(500, "The backend is down"),
  });
  renderAt("/");
  expect((await screen.findByRole("alert")).textContent).toBe(
    "The backend is down",
  );
  await expect(api.getLatestRun()).rejects.toThrow("The backend is down");
});

it("counts claims left for a handler", async () => {
  stubApi({
    "GET /api/claims": [summary, { ...summary, status: "left_for_handler" }],
  });
  renderAt("/");
  expect(await screen.findByLabelText("Left for a handler: 1")).toBeDefined();
});

const steps: Step[] = [
  {
    step_id: 1,
    thread_id: "t-1",
    kind: "error",
    content: "Overloaded",
    created_at: "2026-12-04T20:15:00+00:00",
  },
  {
    step_id: 2,
    thread_id: "t-2",
    kind: "read",
    content: "Claims manual 9. Repeat claims",
    created_at: "2026-12-04T20:16:00+00:00",
  },
];

it("shows what the agent read, failures and attempts on a claim", async () => {
  stubApi({
    "GET /api/claims/CLM-1002": {
      ...claim,
      status: "left_for_handler",
      attempts: 2,
    },
    "GET /api/claims/CLM-1002/steps": steps,
    "GET /api/policies/POL-2002": policy,
    "GET /api/customers/CUS-3002/claims": history,
  });
  renderAt("/claims/CLM-1002");
  const reading = (
    await screen.findByRole("heading", { name: "What the agent read" })
  ).closest("section");
  if (!reading) throw new Error("No reading panel");
  expect(
    await within(reading).findByText("Claims manual 9. Repeat claims"),
  ).toBeDefined();
  expect(screen.getByText("Failed")).toBeDefined();
  expect(screen.getByText("Overloaded")).toBeDefined();
  expect(screen.getByText("Read")).toBeDefined();
  expect(screen.getByText("Failed attempts")).toBeDefined();
  expect(screen.getByText(/failed on this claim twice/)).toBeDefined();
});

it("says when the agent hasn't read anything yet", async () => {
  stubApi({
    "GET /api/claims/CLM-1002": claim,
    "GET /api/claims/CLM-1002/steps": [],
    "GET /api/policies/POL-2002": policy,
    "GET /api/customers/CUS-3002/claims": history,
  });
  renderAt("/claims/CLM-1002");
  expect(await screen.findByText(/No sections yet/)).toBeDefined();
  expect(screen.queryByText("Failed attempts")).toBeNull();
});
