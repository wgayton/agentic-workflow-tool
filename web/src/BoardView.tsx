/**
 * The kanban board view: a pure function of its props.
 *
 * Split from the container ({@link ./Board}) so every render acceptance criterion
 * is testable with a server renderer -- loading, polling and optimistic moves are
 * the container's job, not the view's.
 */

import { COLUMN_LABELS, TASK_STATES, type Board, type BoardCard, type BoardEvent, type TaskState } from "./api";
import { isPending } from "./dragModel";

export interface Notice {
  kind: "info" | "error";
  text: string;
}

export interface BoardViewProps {
  board: Board;
  notices: Notice[];
  feed: BoardEvent[];
  selectedTaskId: string | null;
  draggingTaskId: string | null;
  onSelect: (taskId: string | null) => void;
  onDragStart: (taskId: string) => void;
  onDragEnd: () => void;
  onDropOn: (state: TaskState) => void;
  findCard: (board: Board, taskId: string) => BoardCard | undefined;
}

export function BoardView(props: BoardViewProps) {
  const { board, notices, feed, selectedTaskId, draggingTaskId } = props;
  const selected = selectedTaskId ? props.findCard(board, selectedTaskId) : undefined;

  return (
    <div className="kanban">
      <header className="kanban__header">
        <h1>Dispatch board</h1>
        <span className="kanban__hint">drag a card to the next column</span>
      </header>

      <ul className="kanban__notices" aria-live="polite">
        {notices.map((notice, index) => (
          <li key={`${notice.text}-${index}`} className={`notice notice--${notice.kind}`}>
            {notice.text}
          </li>
        ))}
      </ul>

      <div className="kanban__columns">
        {TASK_STATES.map((state) => {
          const column = board.columns.find((entry) => entry.state === state);
          const cards = column?.cards ?? [];
          return (
            <section
              key={state}
              className="column"
              data-state={state}
              onDragOver={(event) => event.preventDefault()}
              onDrop={() => props.onDropOn(state)}
            >
              <h2 className="column__title">
                {COLUMN_LABELS[state]}
                <span className="column__count">{cards.length}</span>
              </h2>
              <ul className="column__cards">
                {cards.length === 0 && <li className="column__empty">no tasks</li>}
                {cards.map((card) => (
                  <li key={card.task_id}>
                    <article
                      className={`card${isPending(board, card.task_id) ? " card--pending" : ""}${
                        card.needs_human ? " card--needs-human" : ""
                      }`}
                      draggable
                      onDragStart={() => props.onDragStart(card.task_id)}
                      onDragEnd={props.onDragEnd}
                      onDoubleClick={() => props.onSelect(card.task_id)}
                      data-task={card.task_id}
                    >
                      <h3 className="card__title">{card.title}</h3>
                      <p className="card__meta">
                        <code>{card.task_id}</code>
                        {card.assignee && <span className="card__assignee">{card.assignee}</span>}
                        {card.story_points > 0 && <span className="card__points">{card.story_points}pt</span>}
                        {draggingTaskId === card.task_id && <span className="card__dragging">dragging</span>}
                      </p>
                      {card.labels.length > 0 && (
                        <ul className="card__labels">
                          {card.labels.map((label) => (
                            <li key={label}>{label}</li>
                          ))}
                        </ul>
                      )}
                      <button
                        type="button"
                        className="card__open"
                        onClick={() => props.onSelect(card.task_id)}
                        aria-label={`Open details for ${card.task_id}`}
                      >
                        details
                      </button>
                    </article>
                  </li>
                ))}
              </ul>
            </section>
          );
        })}
      </div>

      {selected && (
        <aside className="detail" aria-label="Task detail">
          <header className="detail__header">
            <h2>{selected.title}</h2>
            <button type="button" onClick={() => props.onSelect(null)} aria-label="Close detail">
              ×
            </button>
          </header>
          <dl className="detail__grid">
            <dt>Task</dt>
            <dd>
              <code>{selected.task_id}</code>
            </dd>
            <dt>State</dt>
            <dd>{COLUMN_LABELS[selected.state] ?? selected.state}</dd>
            <dt>Attempt</dt>
            <dd>
              {selected.attempt} / {selected.max_retries}
              {selected.needs_human && <strong className="detail__flag">needs human</strong>}
            </dd>
            <dt>Gate files</dt>
            <dd>
              <ul>
                {selected.gate_files.map((file) => (
                  <li key={file}>
                    <code>{file}</code>
                  </li>
                ))}
              </ul>
            </dd>
            <dt>Provenance</dt>
            <dd>
              <ul>
                {selected.derived_from.map((entry) => (
                  <li key={entry}>
                    <code>{entry}</code>
                  </li>
                ))}
              </ul>
            </dd>
          </dl>
          <p className="detail__description">{selected.description}</p>
        </aside>
      )}

      <section className="feed" aria-label="Activity feed">
        <h2>Activity</h2>
        {feed.length === 0 && <p className="feed__empty">no events yet</p>}
        <ul>
          {feed.map((event) => (
            <li key={event.event_id}>
              <code>{event.actor}</code> {event.summary}
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}