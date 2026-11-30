/**
 * Gates for `task-epic-kanban-ui-story-api-client`.
 *
 * One test per acceptance criterion in specs/task-epic-kanban-ui-story-api-client/spec.md.
 */

import { describe, expect, it } from "bun:test";

import {
  ApiError,
  COLUMN_LABELS,
  TASK_STATES,
  TransitionRejected,
  createClient,
  resolveConfig,
  type BoardCard,
} from "../src/api";

/** A fetch stand-in that answers from a scripted table. */
function fakeFetch(routes: Record<string, { status?: number; body?: unknown }>): typeof fetch {
  return (async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(typeof input === "string" ? input : (input as Request).url ?? input);
    const route = routes[url] ?? routes[new URL(url).pathname] ?? { status: 404, body: {} };
    const status = route.status ?? 200;
    return new Response(JSON.stringify(route.body ?? {}), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  }) as unknown as typeof fetch;
}

function card(overrides: Partial<BoardCard> = {}): BoardCard {
  return {
    task_id: "task-a",
    title: "Task A",
    description: "",
    state: "ready",
    story_id: "story-a",
    position: 0,
    attempt: 1,
    max_retries: 3,
    story_points: 2,
    labels: [],
    assignee: "",
    branch: "",
    gate_files: [],
    derived_from: [],
    needs_human: false,
    updated_at: "",
    ...overrides,
  };
}

describe("ac1: the base URL is injected and a missing one fails at startup", () => {
  it("reads the base URL from config", () => {
    expect(resolveConfig({ DISPATCH_API_URL: "http://127.0.0.1:8787/" })).toEqual({
      baseUrl: "http://127.0.0.1:8787",
    });
  });

  it("accepts the VITE_ prefixed variable for static builds", () => {
    expect(resolveConfig({ VITE_DISPATCH_API_URL: "http://api.home.arpa" }).baseUrl).toBe(
      "http://api.home.arpa",
    );
  });

  it("fails with a clear message when no base URL is configured", () => {
    expect(() => resolveConfig({})).toThrow(ApiError);
    expect(() => resolveConfig({ DISPATCH_API_URL: "   " })).toThrow(/No API base URL/);
  });
});

describe("ac2: board() returns ordered columns of position-sorted cards", () => {
  const client = createClient(
    { baseUrl: "http://api" },
    fakeFetch({
      "/board": {
        body: [
          card({ task_id: "b", state: "ready", position: 2 }),
          card({ task_id: "a", state: "ready", position: 1 }),
          card({ task_id: "c", state: "in_progress", position: 5 }),
        ],
      },
    }),
  );

  it("orders columns by the documented state machine", async () => {
    const board = await client.board();
    expect(board.columns.map((column) => column.state)).toEqual([...TASK_STATES]);
    expect(board.columns.map((column) => column.label)).toEqual([
      ...TASK_STATES.map((state) => COLUMN_LABELS[state]),
    ]);
  });

  it("sorts cards by position inside a column", async () => {
    const board = await client.board();
    const ready = board.columns.find((column) => column.state === "ready");
    expect(ready?.cards.map((entry) => entry.task_id)).toEqual(["a", "b"]);
  });

  it("keeps an unknown state visible instead of dropping it", async () => {
    const odd = createClient(
      { baseUrl: "http://api" },
      fakeFetch({
        "/board": { body: [card({ state: "paused" as unknown as BoardCard["state"] })] },
      }),
    );
    const board = await odd.board();
    expect(board.columns.some((column) => (column.state as string) === "paused")).toBe(true);
  });
});

describe("ac3: transition() posts {to, reason} and types a 409", () => {
  it("posts the reason and returns the updated card", async () => {
    let sent: { method?: string; body?: string } = {};
    const capturing = (async (_input: unknown, init?: RequestInit) => {
      sent = { method: init?.method, body: init?.body as string };
      return new Response(JSON.stringify(card({ state: "in_progress" })), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as unknown as typeof fetch;
    const client = createClient({ baseUrl: "http://api" }, capturing);

    const updated = await client.transition("task-a", "in_progress", "starting work");
    expect(sent.method).toBe("POST");
    expect(JSON.parse(String(sent.body))).toEqual({ to: "in_progress", reason: "starting work" });
    expect(updated.state).toBe("in_progress");
  });

  it("surfaces a 409 as a typed conflict carrying the server reason", async () => {
    const client = createClient(
      { baseUrl: "http://api" },
      fakeFetch({
        "/tasks/task-a/transition": {
          status: 409,
          body: { detail: "task-a is in done; done is terminal" },
        },
      }),
    );
    const error = await client.transition("task-a", "in_progress", "why").catch((e) => e);
    expect(error).toBeInstanceOf(TransitionRejected);
    expect((error as TransitionRejected).reason).toBe("task-a is in done; done is terminal");
    expect((error as TransitionRejected).status).toBe(409);
  });

  it("surfaces an illegal transition (400) the same way", async () => {
    const client = createClient(
      { baseUrl: "http://api" },
      fakeFetch({
        "/tasks/task-a/transition": { status: 400, body: { detail: "blocked -> done is illegal" } },
      }),
    );
    await expect(client.transition("task-a", "done", "x")).rejects.toBeInstanceOf(TransitionRejected);
  });
});

describe("ac4: events() returns the page and the latest id", () => {
  const client = createClient(
    { baseUrl: "http://api" },
    fakeFetch({
      "/events": {
        body: {
          events: [
            { event_id: "e1", entity: "task", entity_id: "task-a", type: "transition", actor: "impl" },
            { event_id: "e2", entity: "task", entity_id: "task-b", type: "claimed", actor: "rev" },
          ],
          latest_id: "e2",
        },
      },
    }),
  );

  it("passes the since cursor through and returns events", async () => {
    const page = await client.events("e1");
    expect(page.events.map((event) => event.event_id)).toEqual(["e1", "e2"]);
    expect(page.latest_id).toBe("e2");
  });

  it("derives a summary when the API omits one", async () => {
    const page = await client.events();
    expect(page.events[0].summary).toBe("task task-a transition");
  });
});

describe("transport failures carry a reason", () => {
  it("reports an unreachable API instead of an empty board", async () => {
    const client = createClient({ baseUrl: "http://api" }, (async () => {
      throw new Error("ECONNREFUSED");
    }) as unknown as typeof fetch);
    await expect(client.board()).rejects.toThrow(/Cannot reach the dispatch plane/);
  });
});