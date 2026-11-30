/**
 * Board container: owns loading, polling and optimistic moves, and renders the
 * pure {@link BoardView}. Nothing here is a source of truth -- the server answer
 * always wins (docs/08 section 2).
 */

import { useCallback, useEffect, useRef, useState } from "react";

import type { Board, BoardCard, BoardEvent, TaskState } from "./api";
import {
  confirmMove,
  emptyBoard,
  findCard,
  markPending,
  optimisticMove,
  rollbackMove,
} from "./dragModel";
import { createEventPoller } from "./poller";
import { BoardView, type Notice } from "./BoardView";

export interface BoardProps {
  client: {
    board(): Promise<Board>;
    transition(taskId: string, to: TaskState, reason: string): Promise<BoardCard>;
    events(since?: string): Promise<{ events: BoardEvent[]; latest_id: string }>;
  };
  /** Injected for tests. */
  now?: () => string;
}

export function Board({ client, now = () => new Date().toISOString() }: BoardProps) {
  const [board, setBoard] = useState<Board>(emptyBoard);
  const [loading, setLoading] = useState(true);
  const [notices, setNotices] = useState<Notice[]>([]);
  const [feed, setFeed] = useState<BoardEvent[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [dragging, setDragging] = useState<string | null>(null);
  const boardRef = useRef<Board>(board);

  const pushNotice = useCallback((notice: Notice) => {
    setNotices((previous) => [notice, ...previous].slice(0, 5));
  }, []);

  const refresh = useCallback(async () => {
    try {
      const next = await client.board();
      boardRef.current = next;
      setBoard(next);
    } catch (error) {
      pushNotice({ kind: "error", text: reasonOf(error) });
    }
  }, [client, pushNotice]);

  // Initial load; the poller then keeps the board tracking other agents.
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      await refresh();
      if (!cancelled) {
        setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [refresh]);

  useEffect(() => {
    const poller = createEventPoller((since) => client.events(since), {
      onNewEvents: async (events) => {
        setFeed((previous) => [...events].reverse().concat(previous).slice(0, 50));
        await refresh();
      },
      onPollError: (reason) => pushNotice({ kind: "error", text: reason }),
    });
    poller.start();
    return () => poller.stop();
  }, [client, refresh, pushNotice]);

  async function move(taskId: string, to: TaskState) {
    const original = boardRef.current;
    const outcome = optimisticMove(original, taskId, to, Date.now());
    if (outcome.kind === "no-op") {
      return;
    }
    if (outcome.kind === "illegal") {
      pushNotice({ kind: "error", text: outcome.reason });
      return;
    }

    const optimistic = markPending(outcome.board, taskId);
    boardRef.current = optimistic;
    setBoard(optimistic);

    try {
      const updated = await client.transition(taskId, to, `dragged to ${to} at ${now()}`);
      const confirmed = confirmMove(outcome.board, taskId, updated);
      boardRef.current = confirmed;
      setBoard(confirmed);
      setSelected(null);
    } catch (error) {
      const reason = reasonOf(error);
      const restored = rollbackMove(optimistic, taskId, original, reason).board;
      boardRef.current = restored;
      setBoard(restored);
      pushNotice({ kind: "error", text: reason });
    }
  }

  if (loading) {
    return <p className="board board--loading">Loading the board…</p>;
  }

  return (
    <BoardView
      board={board}
      notices={notices}
      feed={feed}
      selectedTaskId={selected}
      draggingTaskId={dragging}
      onSelect={setSelected}
      onDragStart={setDragging}
      onDragEnd={() => setDragging(null)}
      onDropOn={(state) => {
        if (dragging) {
          void move(dragging, state);
          setDragging(null);
        }
      }}
      findCard={findCard}
    />
  );
}

export { BoardView };

function reasonOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}