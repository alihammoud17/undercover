import { useCallback } from "react";
import { api } from "../api";
import { REFRESH_MS, useLoad } from "../useLoad";
import { Message } from "./Message";

export function ReadingPanel({ claimId }: Readonly<{ claimId: string }>) {
  const load = useCallback(() => api.listSteps(claimId), [claimId]);
  const { data: steps, error } = useLoad(load, REFRESH_MS);
  const reads = steps?.filter((step) => step.kind === "read") ?? [];

  return (
    <section className="panel" aria-labelledby="reading-title">
      <h2 id="reading-title">What the agent read</h2>
      {!steps && <Message error={error} />}
      {steps && reads.length === 0 && (
        <p className="muted">
          No sections yet. The sections of the policy wording and the claims
          manual the agent reads appear here.
        </p>
      )}
      {reads.length > 0 && (
        <ul className="reads">
          {reads.map((step) => (
            <li key={step.step_id}>{step.content}</li>
          ))}
        </ul>
      )}
    </section>
  );
}
