/** Append-only audit journal so every mutation is reviewable after the fact. */
import { appendFileSync, mkdirSync } from "node:fs";
import { JOURNAL_FILE, STATE_DIR } from "./config";

export interface JournalRecord {
  ts: string;
  tool: string;
  action: string;
  status: "ok" | "error" | "dry-run";
  detail: unknown;
}

export function journal(record: Omit<JournalRecord, "ts">): void {
  try {
    mkdirSync(STATE_DIR, { recursive: true });
    const line = JSON.stringify({ ts: new Date().toISOString(), ...record }) + "\n";
    appendFileSync(JOURNAL_FILE, line);
  } catch (err) {
    process.stderr.write(`[podman-proxy] journal write failed: ${(err as Error).message}\n`);
  }
}
