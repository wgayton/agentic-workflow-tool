/**
 * Gates for `task-epic-kanban-ui-story-live-feed`.
 *
 * One test per acceptance criterion in specs/task-epic-kanban-ui-story-live-feed/spec.md.
 */

import { describe, expect, it } from "bun:test";

import type { BoardEvent, EventsPage } from "../src/api";
import { createEventPoller } from "../src/poller";

function event(id: string, type = "transition"): BoardEvent {
  return {
    event_id: id,
    entity: "task",
    entity_id: "task-a",
    type,
    actor: "implementer",
    at: "",
    summary: `task task-a ${type}`,
  };
}

/** A fake timer queue so polling is deterministic and instant. */
function fakeTimers() {
  const queue: Array<() => void> = [];
  return {
    setTimeoutImpl: (handler: () => void) => {
      queue.push(handler);
      return queue.length;
    },
    clearTimeoutImpl: () => {},
    /** Run every queued tick and wait for the resulting async work. */
    async tick(): Promise<void> {
      const pending = queue.splice(0, queue.length);
      await Promise.all(pending.map((handler) => handler()));
      await Promise.resolve();
      await Promise.resolve();
    },
    get queued() {
      return queue.length;
    },
  };
}

function scriptedFetch(pages: EventsPage[], failure?: string) {
  const calls: string[] = [];
  const fetchEvents = async (since: string) => {
    calls.push(since);
    if (failure && calls.length > 1) {
      throw new Error(failure);
    }
    return pages[Math.min(calls.length - 1, pages.length - 1)];
  };
  return { fetchEvents, calls };
}

describe("ac1: the poller resumes and never re-processes an event", () => {
  it("advances the cursor to the latest event id", async () => {
    const timers = fakeTimers();
    const { fetchEvents, calls } = scriptedFetch([
      { events: [event("e1"), event("e2")], latest_id: "e2" },
    ]);
    const poller = createEventPoller(fetchEvents, {
      onNewEvents: () => {},
      setTimeoutImpl: timers.setTimeoutImpl,
      clearTimeoutImpl: timers.clearTimeoutImpl,
    });

    poller.start();
    await timers.tick();
    await timers.tick();

    expect(calls[0]).toBe("");
    expect(calls[1]).toBe("e2");
  });
});

describe("ac2: new events refresh the board exactly once", () => {
  it("refreshes once per poll with new events", async () => {
    const timers = fakeTimers();
    const { fetchEvents } = scriptedFetch([
      { events: [event("e1")], latest_id: "e1" },
      { events: [], latest_id: "e1" },
    ]);
    let refreshes = 0;
    const poller = createEventPoller(fetchEvents, {
      onNewEvents: () => {
        refreshes += 1;
      },
      setTimeoutImpl: timers.setTimeoutImpl,
      clearTimeoutImpl: timers.clearTimeoutImpl,
    });

    poller.start();
    await timers.tick(); // first poll reports an event -> one refresh
    await timers.tick(); // second poll is empty -> no refresh

    expect(refreshes).toBe(1);
  });
});

describe("ac3: a failing poll is reported, not fatal", () => {
  it("keeps polling and reports the reason", async () => {
    const timers = fakeTimers();
    const { fetchEvents } = scriptedFetch([{ events: [event("e1")], latest_id: "e1" }], "ECONNREFUSED");
    const reasons: string[] = [];
    let refreshes = 0;
    const poller = createEventPoller(fetchEvents, {
      onNewEvents: () => {
        refreshes += 1;
      },
      onPollError: (reason) => reasons.push(reason),
      setTimeoutImpl: timers.setTimeoutImpl,
      clearTimeoutImpl: timers.clearTimeoutImpl,
    });

    poller.start();
    await timers.tick(); // success
    await timers.tick(); // failure
    await timers.tick(); // keeps polling after the failure

    expect(refreshes).toBe(1);
    expect(reasons).toContain("ECONNREFUSED");
    expect(poller.running).toBe(true);
  });
});

describe("ac4: polling stops when the board is closed", () => {
  it("stop() prevents further polls", async () => {
    const timers = fakeTimers();
    const { fetchEvents, calls } = scriptedFetch([{ events: [event("e1")], latest_id: "e1" }]);
    const poller = createEventPoller(fetchEvents, {
      onNewEvents: () => {},
      setTimeoutImpl: timers.setTimeoutImpl,
      clearTimeoutImpl: timers.clearTimeoutImpl,
    });

    poller.start();
    await timers.tick();
    poller.stop();
    await timers.tick();

    expect(poller.running).toBe(false);
    expect(calls.length).toBe(1);
  });

  it("start() twice does not double-poll", async () => {
    const timers = fakeTimers();
    const { fetchEvents, calls } = scriptedFetch([{ events: [], latest_id: "" }]);
    const poller = createEventPoller(fetchEvents, {
      onNewEvents: () => {},
      setTimeoutImpl: timers.setTimeoutImpl,
      clearTimeoutImpl: timers.clearTimeoutImpl,
    });

    poller.start();
    poller.start();
    await timers.tick();

    expect(calls.length).toBe(1);
  });
});