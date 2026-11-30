/**
 * Optimistic drag-and-drop model for the kanban board.
 *
 * Pure functions so every acceptance criterion of the drag story is testable
 * without a DOM: the UI applies {@link optimisticMove} before the request and
 * reconciles with {@link confirmMove} or {@link rollbackMove} afterwards.
 */

import { COLUMN_LABELS, TASK_STATES, type Board, type BoardCard, type TaskState } from "./api";

export type MoveOutcome =
  | { kind: "no-op"; board: Board }
  | { kind: "applied"; board: Board; from: TaskState; to: TaskState }
  | { kind: "illegal"; board: Board; reason: string };

export const SAME_COLUMN_REASON = "card is already in that column";

/** Apply a move locally, before the server has answered. */
export function optimisticMove(
  board: Board,
  taskId: string,
  to: TaskState,
  position = Number.MAX_SAFE_INTEGER,
): MoveOutcome {
  const from = findColumn(board, taskId);
  if (from === undefined) {
    return { kind: "illegal", board, reason: `unknown card ${taskId}` };
  }
  if (from === to) {
    return { kind: "no-op", board };
  }
  return {
    kind: "applied",
    board: withCardIn(board, taskId, to, position),
    from,
    to,
  };
}

/** Server confirmed the move: keep the optimistic board, drop the pending flag. */
export function confirmMove(board: Board, taskId: string, card: BoardCard): Board {
  return replaceCard(board, taskId, card);
}

/** Server rejected or the request failed: restore the card where it was. */
export function rollbackMove(board: Board, taskId: string, original: Board, reason: string): MoveOutcome {
  void reason;
  const restored = replaceCard(original, taskId, cardById(original, taskId) ?? cardById(board, taskId)!);
  return { kind: "illegal", board: restored, reason };
}

/** True when the board currently shows the card pending a server answer. */
export function isPending(board: Board, taskId: string): boolean {
  const card = findCard(board, taskId);
  return card !== undefined && card.labels.includes("pending");
}

/** Mark a card as optimistically moved and awaiting confirmation. */
export function markPending(board: Board, taskId: string): Board {
  return mapCard(board, taskId, (card) => ({
    ...card,
    labels: card.labels.includes("pending") ? card.labels : [...card.labels, "pending"],
  }));
}

export function findCard(board: Board, taskId: string): BoardCard | undefined {
  for (const column of board.columns) {
    const found = column.cards.find((card) => card.task_id === taskId);
    if (found) {
      return found;
    }
  }
  return undefined;
}

export function findColumn(board: Board, taskId: string): TaskState | undefined {
  for (const column of board.columns) {
    if (column.cards.some((card) => card.task_id === taskId)) {
      return column.state;
    }
  }
  return undefined;
}

/** Every state gets a column, in state-machine order, even with no cards. */
export function emptyBoard(): Board {
  return {
    columns: TASK_STATES.map((state) => ({ state, label: COLUMN_LABELS[state], cards: [] })),
  };
}

function cardById(board: Board, taskId: string): BoardCard | undefined {
  return findCard(board, taskId);
}

function withCardIn(board: Board, taskId: string, to: TaskState, position: number): Board {
  const card = findCard(board, taskId);
  if (!card) {
    return board;
  }
  const stripped: Board = {
    columns: board.columns.map((column) => ({
      ...column,
      cards: column.cards.filter((entry) => entry.task_id !== taskId),
    })),
  };
  return appendCard(stripped, { ...card, state: to, position }, position);
}

function appendCard(board: Board, card: BoardCard, position: number): Board {
  return {
    columns: board.columns.map((column) =>
      column.state === card.state
        ? {
            ...column,
            cards: [...column.cards, { ...card, position }].sort(
              (a, b) => a.position - b.position || a.task_id.localeCompare(b.task_id),
            ),
          }
        : column,
    ),
  };
}

function replaceCard(board: Board, taskId: string, replacement: BoardCard | undefined): Board {
  if (!replacement) {
    return board;
  }
  const stripped: Board = {
    columns: board.columns.map((column) => ({
      ...column,
      cards: column.cards.filter((entry) => entry.task_id !== taskId),
    })),
  };
  return appendCard(stripped, replacement, replacement.position);
}

function mapCard(board: Board, taskId: string, change: (card: BoardCard) => BoardCard): Board {
  return {
    columns: board.columns.map((column) => ({
      ...column,
      cards: column.cards.map((card) => (card.task_id === taskId ? change(card) : card)),
    })),
  };
}