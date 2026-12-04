import { api } from "../api";
import { dateTime } from "../format";
import { REFRESH_MS, useLoad } from "../useLoad";
import { TodoChip } from "./Chips";
import { Message } from "./Message";

export function RunPanel() {
  const { data: run, error } = useLoad(api.getLatestRun, REFRESH_MS);

  return (
    <section className="panel run-panel" aria-labelledby="run-title">
      <h2 id="run-title">Current run</h2>
      {run === undefined && <Message error={error} />}
      {run === null && (
        <p className="muted">
          No run yet. Runs start from the command line with{" "}
          <code className="mono">uv run -m agent</code>.
        </p>
      )}
      {run && (
        <>
          <p className="small muted">
            Started {dateTime(run.started_at)}, capped at{" "}
            <span className="mono">{run.cap}</span>{" "}
            {run.cap === 1 ? "claim" : "claims"}.{" "}
            {run.finished_at
              ? `Finished ${dateTime(run.finished_at)}.`
              : "Running now."}
          </p>
          {run.todos.length === 0 ? (
            <p className="muted">The agent is planning the run.</p>
          ) : (
            <ol className="todos" aria-label="To-do list">
              {run.todos.map((todo, index) => (
                <li key={`${String(index)}-${todo.content}`}>
                  <TodoChip status={todo.status} />
                  <span>{todo.content}</span>
                </li>
              ))}
            </ol>
          )}
          {run.summary && (
            <>
              <h3>Summary</h3>
              <p className="story run-summary">{run.summary}</p>
            </>
          )}
        </>
      )}
    </section>
  );
}
