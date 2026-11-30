/**
 * App shell: hosts the board and owns the API client.
 *
 * The base URL is injected (resolveConfig), never hard-coded; a missing URL or an
 * unreachable API is reported to the operator, not swallowed (docs/09 section 6).
 */

import { useEffect, useMemo, useState } from "react";

import { ApiError, createClient, resolveConfig } from "./api";
import { Board } from "./Board";
import "./styles.css";

export interface AppProps {
  /** Environment source for the base URL; defaults to process.env/import.meta.env. */
  env?: Record<string, string | undefined>;
  /** Injected for tests. */
  fetchImpl?: typeof fetch;
}

export function App({ env, fetchImpl }: AppProps) {
  const source = env ?? readEnv();
  const [failure, setFailure] = useState<string | null>(null);
  const client = useMemo(() => {
    try {
      return createClient(resolveConfig(source), fetchImpl);
    } catch (error) {
      setFailure(error instanceof ApiError ? error.message : String(error));
      return null;
    }
  }, [source, fetchImpl]);

  if (!client) {
    return (
      <main className="app app--error">
        <h1>Dispatch board</h1>
        <p className="app__reason">{failure}</p>
      </main>
    );
  }

  return (
    <main className="app">
      <Health client={client} />
      <Board client={client} />
    </main>
  );
}

function Health({ client }: { client: ReturnType<typeof createClient> }) {
  const [state, setState] = useState<"checking" | "up" | "down">("checking");

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const ok = await client.health();
      if (!cancelled) {
        setState(ok ? "up" : "down");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [client]);

  if (state === "checking") {
    return <p className="health health--checking">checking the dispatch plane…</p>;
  }
  return (
    <p className={`health health--${state}`}>
      {state === "up" ? "dispatch plane reachable" : "dispatch plane unreachable — is the API running?"}
    </p>
  );
}

function readEnv(): Record<string, string | undefined> {
  const meta = import.meta as unknown as { env?: Record<string, string | undefined> };
  if (meta.env) {
    return meta.env;
  }
  const nodeEnv = (globalThis as { process?: { env?: Record<string, string | undefined> } }).process?.env;
  return nodeEnv ?? {};
}