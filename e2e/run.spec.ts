import { type APIRequestContext, expect, test } from "@playwright/test";

// These tests stand in for the agent by calling the API through the
// dashboard's proxy, and watch the pages update without a reload.

async function send(
  request: APIRequestContext,
  method: "post" | "put",
  path: string,
  data: object,
) {
  const response = await request[method](path, { data });
  expect(response.ok()).toBe(true);
  return (await response.json()) as { run_id: string };
}

const todos = (...items: [string, string][]) => ({
  todos: items.map(([content, status]) => ({ content, status })),
});

test("the queue page shows the run's to-do list", async ({ page, request }) => {
  await page.goto("/");
  const panel = page.locator("section", {
    has: page.getByRole("heading", { name: "Current run" }),
  });
  await expect(panel).toBeVisible();

  const { run_id } = await send(request, "post", "/api/runs", { cap: 2 });
  await send(
    request,
    "put",
    `/api/runs/${run_id}/todos`,
    todos(
      ["Work CLM-1012", "in_progress"],
      ["Work CLM-1013", "to_do"],
      ["Write the summary", "to_do"],
    ),
  );
  const list = panel.getByRole("list", { name: "To-do list" });
  await expect(list.getByRole("listitem")).toHaveCount(3);
  await expect(
    list.getByRole("listitem").filter({ hasText: "Work CLM-1012" }),
  ).toContainText("In progress");
  await expect(panel.getByText(/Running now/)).toBeVisible();

  await send(
    request,
    "put",
    `/api/runs/${run_id}/todos`,
    todos(
      ["Work CLM-1012", "done"],
      ["Work CLM-1013", "left_for_handler"],
      ["Write the summary", "done"],
    ),
  );
  await send(request, "post", `/api/runs/${run_id}/finish`, {
    summary: "Worked 2 claims: 1 approve, 1 left for a handler.",
  });
  await expect(
    list.getByRole("listitem").filter({ hasText: "Work CLM-1012" }),
  ).toContainText("Done");
  await expect(
    list.getByRole("listitem").filter({ hasText: "Work CLM-1013" }),
  ).toContainText("Left for a handler");
  await expect(
    panel.getByText("Worked 2 claims: 1 approve, 1 left for a handler."),
  ).toBeVisible();
});

test("a claim page lists the sections the agent read", async ({
  page,
  request,
}) => {
  await page.goto("/claims/CLM-1014");
  const reading = page.locator("section", {
    has: page.getByRole("heading", { name: "What the agent read" }),
  });
  await expect(reading.getByText(/No sections yet/)).toBeVisible();

  await send(request, "post", "/api/claims/CLM-1014/start", {
    thread_id: "e2e-3",
  });
  await send(request, "post", "/api/claims/CLM-1014/steps", {
    kind: "read",
    content: "Claims manual 7. Interpretation notes",
  });
  await expect(
    reading.getByText("Claims manual 7. Interpretation notes"),
  ).toBeVisible();
});
