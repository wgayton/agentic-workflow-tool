/**
 * Event poller: keeps the board tracking other agents without a websocket.
 *
 * Resumes from the last seen event id (never re-processing an event), refreshes
 * the board once per poll that returned something new, and keeps polling failures
 * visible rather than fatal. Pure timers are injected so it is testable.
 */

import type { BoardEvent, EventsPage } from "./api";

export interface PollerDeps {
  /** Fetch the current board; called only after a poll reports new events. */
  onNewEvents: (events: BoardEvent[]) => Promise<void> | void;
  /** Called when a poll fails; the poller keeps going. */
  onPollError?: (reason: string) => void;
  /** Interval between polls, in milliseconds. */
  intervalMs?: number;
  setTimeoutImpl?: (handler: () => void, ms: number) => unknown;
  clearTimeoutImpl?: (handle: unknown) => void;
}

export interface EventPoller {
  start(): void;
  stop(): void;
  readonly running: boolean;
}

export function createEventPoller(
  fetchEvents: (since: string) => Promise<EventsPage>,
  deps: PollerDeps,
): EventPoller {
  const intervalMs = deps.intervalMs ?? 5000;
  const setTimer = deps.setTimeoutImpl ?? ((handler: () => void, ms: number) => setTimeout(handler, ms));
  const clearTimer = deps.clearTimeoutImpl ?? ((handle: unknown) => clearTimeout(handle as number));

  let timer: unknown = null;
  let since = "";
  let running = false;
  let inFlight = false;

  async function poll(): Promise<void> {
    if (!running || inFlight) {
      return;
    }
    inFlight = true;
    try {
      const page = await fetchEvents(since);
      if (!running) {
        return;
      }
      if (page.events.length > 0) {
        since = page.latest_id;
        await deps.onNewEvents(page.events);
      }
    } catch (error) {
      if (running) {
        deps.onPollError?.(error instanceof Error ? error.message : String(error));
      }
    } finally {
      inFlight = false;
      schedule();
    }
  }

  function schedule(): void {
    if (!running) {
      return;
    }
    timer = setTimer(() => void poll(), intervalMs);
  }

  return {
    start() {
      if (running) {
        return;
      }
      running = true;
      void poll();
    },
    stop() {
      running = false;
      if (timer !== null) {
        clearTimer(timer);
        timer = null;
      }
    },
    get running() {
      return running;
    },
  };
}