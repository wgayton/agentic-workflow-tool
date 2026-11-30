/**
 * Gates for `task-epic-kanban-ui-story-board-render`.
 *
 * The board is rendered with React's server renderer, so these run in bun with no
 * DOM. One test per acceptance criterion in specs/task-epic-kanban-ui-story-board-render/spec.md.
 */

import { describe, expect, it } from "bun:test";
import { renderToStaticMarkup } from "react-dom/server";

import { BoardView } from "../src/BoardView";
import { COLUMN_LABELS, TASK_STATES, type Board, type BoardCard } from "../src/api";

function card(overrides: Partial<BoardCard> = {}): BoardCard {
  return {
    task_id: "task-a",
    title: "Task A",
    description: "Do the thing.",
    state: "ready",
    story_id: "story-a",
    position: 1,
    attempt: 1,
    max_retries: 3,
    story_points: 2,
    labels: ["front-end"],
    assignee: "implementer",
    branch: "",
    gate_files: [],
    derived_from: [],
    needs_human: false,
    updated_at: "",
    ...overrides,
  };
}

/** The view is pure, so a server render is deterministic and synchronous. */
function renderView(board: Board): string {
  return renderToStaticMarkup(
    <BoardView
      board={board}
      notices={[]}
      feed={[]}
      selectedTaskId={null}
      draggingTaskId={null}
      onSelect={() => {}}
      onDragStart={() => {}}
      onDragEnd={() => {}}
      onDropOn={() => {}}
      findCard={(candidate, taskId) =>
        candidate.columns.flatMap((column) => column.cards).find((card) => card.task_id === taskId)
      }
    />,
  );
}

function boardOf(cards: BoardCard[]): Board {
  return {
    columns: TASK_STATES.map((state) => ({
      state,
      label: COLUMN_LABELS[state],
      cards: cards.filter((entry) => entry.state === state),
    })),
  };
}

describe("ac1: every state gets a column, in order, even when empty", () => {
  it("renders one column per state in state-machine order", () => {
    const html = renderView(boardOf([]));
    for (const state of TASK_STATES) {
      expect(html).toContain(`data-state="${state}"`);
    }
    const order = TASK_STATES.map((state) => html.indexOf(`data-state="${state}"`));
    expect(order).toEqual([...order].sort((a, b) => a - b));
  });
});

describe("ac2: a card shows its id, title, points, labels and assignee", () => {
  it("renders the card content", () => {
    const labelled = card({ labels: ["front-end", "kanban"] });
    const html = renderView(boardOf([labelled]));
    expect(html).toContain("Task A");
    expect(html).toContain("task-a");
    expect(html).toContain("implementer");
    expect(html).toContain("2pt");
    expect(html).toContain("front-end");
  });
});

describe("ac3: an unreachable API renders an explicit error state", () => {
  it("shows the failure reason instead of a blank board", () => {
    const html = renderToStaticMarkup(
      <BoardView
        board={boardOf([])}
        notices={[{ kind: "error", text: "cannot reach the dispatch plane at http://api" }]}
        feed={[]}
        selectedTaskId={null}
        draggingTaskId={null}
        onSelect={() => {}}
        onDragStart={() => {}}
        onDragEnd={() => {}}
        onDropOn={() => {}}
        findCard={() => undefined}
      />,
    );
    expect(html).toContain("cannot reach the dispatch plane");
    // ...and the columns are still rendered, so the board is never blank.
    expect(html).toContain('data-state="ready"');
  });
});

describe("ac4: an empty board renders an explicit empty state per column", () => {
  it("marks every empty column", () => {
    const html = renderView(boardOf([]));
    expect((html.match(/no tasks/g) ?? []).length).toBe(TASK_STATES.length);
  });
});