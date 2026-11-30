/**
 * Typed client for the dispatch plane REST API.
 *
 * The board is a *projection* consumer (docs/08 section 2): Postgres is
 * authoritative, this client only ever reads /board and /events and writes through
 * the guarded /tasks/{id}/transition endpoint. No authentication by design -- the
 * API is loopback/Caddy-only (docs/08 section 9).
 */

/** Task states are kanban columns; this order is the board column order. */
export const TASK_STATES = [
  "backlog",
  "ready",
  "claimed",
  "in_progress",
  "verifying",
  "done",
  "failed",
  "blocked",
] as const;

export type TaskState = (typeof TASK_STATES)[number];

export const COLUMN_LABELS: Record<TaskState, string> = {
  backlog: "Backlog",
  ready: "Ready",
  claimed: "Claimed",
  in_progress: "In Progress",
  verifying: "Verifying",
  done: "Done",
  failed: "Failed",
  blocked: "Blocked",
};

/** One task as the board endpoint projects it. */
export interface BoardCard {
  task_id: string;
  title: string;
  description: string;
  state: TaskState;
  story_id: string;
  position: number;
  attempt: number;
  max_retries: number;
  story_points: number;
  labels: string[];
  assignee: string;
  branch: string;
  gate_files: string[];
  derived_from: string[];
  needs_human: boolean;
  updated_at: string;
}

export interface BoardEvent {
  event_id: string;
  entity: string;
  entity_id: string;
  type: string;
  actor: string;
  at: string;
  summary: string;
}

export interface Board {
  columns: Array<{ state: TaskState; label: string; cards: BoardCard[] }>;
}

export interface EventsPage {
  events: BoardEvent[];
  latest_id: string;
}

/** Raised for any transport/parse failure; carries the reason for the UI to show. */
export class ApiError extends Error {
  readonly status: number;
  readonly reason: string;

  constructor(message: string, options: { status?: number; reason?: string } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = options.status ?? 0;
    this.reason = options.reason ?? message;
  }
}

/** Raised when the server rejects a transition (409) or it is illegal (400). */
export class TransitionRejected extends ApiError {
  readonly taskId: string;
  readonly to: TaskState;

  constructor(taskId: string, to: TaskState, reason: string, status = 409) {
    super(`Cannot move ${taskId} to ${to}: ${reason}`, { status, reason });
    this.name = "TransitionRejected";
    this.taskId = taskId;
    this.to = to;
  }
}

export interface ClientConfig {
  /** Base URL of the dispatch plane, e.g. "http://127.0.0.1:8787". Never hard-coded. */
  baseUrl: string;
}

export function resolveConfig(source: Record<string, string | undefined> = {}): ClientConfig {
  const baseUrl = source.DISPATCH_API_URL ?? source.VITE_DISPATCH_API_URL ?? "";
  if (!baseUrl.trim()) {
    throw new ApiError(
      "No API base URL configured: set DISPATCH_API_URL (or VITE_DISPATCH_API_URL) before loading the board",
    );
  }
  return { baseUrl: baseUrl.trim().replace(/\/+$/, "") };
}

export interface DispatchClient {
  board(): Promise<Board>;
  transition(taskId: string, to: TaskState, reason: string): Promise<BoardCard>;
  events(since?: string): Promise<EventsPage>;
  health(): Promise<boolean>;
}

type RequestInit = { method?: string; body?: unknown };

export function createClient(config: ClientConfig, fetchImpl: typeof fetch = fetch): DispatchClient {
  const baseUrl = config.baseUrl.replace(/\/+$/, "");

  async function request(path: string, init: RequestInit = {}): Promise<unknown> {
    let response: Response;
    try {
      response = await fetchImpl(`${baseUrl}${path}`, {
        method: init.method ?? "GET",
        headers: init.body === undefined ? undefined : { "Content-Type": "application/json" },
        body: init.body === undefined ? undefined : JSON.stringify(init.body),
      });
    } catch (cause) {
      throw new ApiError(`Cannot reach the dispatch plane at ${baseUrl}: ${String(cause)}`);
    }
    const text = await response.text();
    const payload: unknown = text ? JSON.parse(text) : {};
    if (!response.ok) {
      const reason =
        payload && typeof payload === "object" && "detail" in payload
          ? String((payload as { detail: unknown }).detail)
          : `HTTP ${response.status}`;
      throw new ApiError(`${init.method ?? "GET"} ${path} failed: ${reason}`, {
        status: response.status,
        reason,
      });
    }
    return payload;
  }

  function toCard(value: unknown): BoardCard {
    const card = value as Partial<BoardCard>;
    if (!card || typeof card.task_id !== "string") {
      throw new ApiError("The board endpoint returned a card without a task_id");
    }
    return {
      task_id: card.task_id,
      title: card.title ?? card.task_id,
      description: card.description ?? "",
      state: card.state ?? "backlog",
      story_id: card.story_id ?? "",
      position: typeof card.position === "number" ? card.position : 0,
      attempt: card.attempt ?? 0,
      max_retries: card.max_retries ?? 3,
      story_points: card.story_points ?? 0,
      labels: card.labels ?? [],
      assignee: card.assignee ?? "",
      branch: card.branch ?? "",
      gate_files: card.gate_files ?? [],
      derived_from: card.derived_from ?? [],
      needs_human: card.needs_human ?? false,
      updated_at: card.updated_at ?? "",
    };
  }

  function toBoard(payload: unknown): Board {
    const byState = new Map<TaskState, BoardCard[]>(TASK_STATES.map((state) => [state, []]));
    const raw = Array.isArray(payload) ? payload : [];
    for (const entry of raw) {
      const card = toCard(entry);
      const bucket = byState.get(card.state);
      if (bucket) {
        bucket.push(card);
      } else {
        // An unknown state still gets shown rather than silently dropped.
        byState.set(card.state, [card]);
      }
    }
    const columns = [...byState.entries()].map(([state, cards]) => ({
      state,
      label: COLUMN_LABELS[state] ?? state,
      cards: cards.sort((a, b) => a.position - b.position || a.task_id.localeCompare(b.task_id)),
    }));
    return { columns };
  }

  return {
    async board() {
      return toBoard(await request("/board"));
    },

    async transition(taskId: string, to: TaskState, reason: string) {
      try {
        const payload = await request(`/tasks/${encodeURIComponent(taskId)}/transition`, {
          method: "POST",
          body: { to, reason },
        });
        return toCard(payload);
      } catch (error) {
        if (error instanceof ApiError && (error.status === 409 || error.status === 400)) {
          throw new TransitionRejected(taskId, to, error.reason, error.status);
        }
        throw error;
      }
    },

    async events(since = "") {
      const query = since ? `?since=${encodeURIComponent(since)}` : "";
      const payload = (await request(`/events${query}`)) as {
        events?: unknown[];
        latest_id?: string;
      };
      const events = (payload.events ?? []).map((entry) => {
        const event = entry as Partial<BoardEvent>;
        return {
          event_id: event.event_id ?? "",
          entity: event.entity ?? "",
          entity_id: event.entity_id ?? "",
          type: event.type ?? "",
          actor: event.actor ?? "",
          at: event.at ?? "",
          summary: event.summary ?? `${event.entity ?? ""} ${event.entity_id ?? ""} ${event.type ?? ""}`,
        };
      });
      const latest = events.reduce((max, event) => (event.event_id > max ? event.event_id : max), since);
      return { events, latest_id: latest };
    },

    async health() {
      try {
        await request("/health");
        return true;
      } catch {
        return false;
      }
    },
  };
}