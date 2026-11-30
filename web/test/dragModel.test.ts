/**
 * Gates for `task-epic-kanban-ui-story-drag-transition`.
 *
 * One test per acceptance criterion in specs/task-epic-kanban-ui-story-drag-transition/spec.md.
 */

import { describe, expect, it } from "bun:test";

import { COLUMN_LABELS, TASK_STATES, type Board, type BoardCard } from "../src/api";
import {
  SAME_COLUMN_REASON,
  confirmMove,
  emptyBoard,
  findCard,
  findColumn,
  isPending,
  markPending,
  optimisticMove,
  rollbackMove,
} from "../src/dragModel";

function card(overrides: Partial<BoardCard> = {}): BoardCard {
  return {
    task_id: "task-a",
    title: "Task A",
    description: "",
    state: "ready",
    story_id: "story-a",
    position: 1,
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

function boardWith(cards: BoardCard[]): Board {
  const board = emptyBoard();
  for (const entry of cards) {
    const column = board.columns.find((candidate) => candidate.state === entry.state);
    column?.cards.push(entry);
  }
  return board;
}

const board = boardWith([card({ task_id: "task-a", state: "ready", position: 1 })]);

describe("ac1: a legal move updates the column and is confirmed", () => {
  it("moves the card optimistically", () => {
    const outcome = optimisticMove(board, "task-a", "in_progress");
    expect(outcome.kind).toBe("applied");
    expect(findColumn(outcome.board, "task-a")).toBe("in_progress");
  });

  it("keeps the server's version of the card once confirmed", () => {
    const moved = optimisticMove(board, "task-a", "in_progress");
    const server = card({
      task_id: "task-a",
      state: "in_progress",
      position: 7,
      assignee: "reviewer",
    });
    const confirmed = confirmMove(moved.board, "task-a", server);
    const shown = findCard(confirmed, "task-a");
    expect(shown?.assignee).toBe("reviewer");
    expect(shown?.position).toBe(7);
  });
});

describe("ac2: a rejected move restores the card and explains why", () => {
  it("restores the original column on rejection", () => {
    const moved = optimisticMove(board, "task-a", "in_progress");
    const outcome = rollbackMove(moved.board, "task-a", board, "done is terminal");
    expect(outcome.kind).toBe("illegal");
    expect(findColumn(outcome.board, "task-a")).toBe("ready");
    expect(outcome.kind === "illegal" && outcome.reason).toBe("done is terminal");
  });

  it("drops the optimistic position so the card returns where it was", () => {
    const moved = optimisticMove(board, "task-a", "in_progress");
    const outcome = rollbackMove(moved.board, "task-a", board, "illegal");
    expect(findCard(outcome.board, "task-a")?.position).toBe(1);
  });
});

describe("ac3: a network failure restores the card and reports the reason", () => {
  it("reports the transport failure reason", () => {
    const moved = optimisticMove(board, "task-a", "verifying");
    const outcome = rollbackMove(moved.board, "task-a", board, "cannot reach the dispatch plane");
    expect(findColumn(outcome.board, "task-a")).toBe("ready");
    expect(outcome.kind === "illegal" && outcome.reason).toMatch(/cannot reach/);
  });
});

describe("ac4: dragging within the same column is a no-op", () => {
  it("makes no change and reports the no-op reason", () => {
    const outcome = optimisticMove(board, "task-a", "ready");
    expect(outcome.kind).toBe("no-op");
    expect(outcome.board).toBe(board);
  });

  it("exposes the no-op reason for the UI", () => {
    expect(SAME_COLUMN_REASON).toBe("card is already in that column");
  });
});

describe("supporting behaviour the board depends on", () => {
  it("every state gets a column, in state-machine order", () => {
    expect(emptyBoard().columns.map((column) => column.state)).toEqual([...TASK_STATES]);
    expect(emptyBoard().columns[0].label).toBe(COLUMN_LABELS[TASK_STATES[0]]);
  });

  it("tracks a pending card until the server answers", () => {
    const pending = markPending(board, "task-a");
    expect(isPending(pending, "task-a")).toBe(true);
    expect(isPending(board, "task-a")).toBe(false);
    // Marking twice does not duplicate the flag.
    expect(markPending(pending, "task-a")).toEqual(pending);
  });

  it("reports an unknown card instead of guessing", () => {
    expect(optimisticMove(board, "task-nope", "done").kind).toBe("illegal");
  });
});