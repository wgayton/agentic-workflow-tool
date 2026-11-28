/** Small exec helper: no shell interpretation, bounded time and output. */
import { execFile } from "node:child_process";

export interface RunResult {
  ok: boolean;
  code: number | null;
  signal?: string;
  stdout: string;
  stderr: string;
  timedOut: boolean;
}

export interface RunOptions {
  timeoutMs?: number;
  env?: Record<string, string>;
  cwd?: string;
}

const MAX_BUFFER = 4 * 1024 * 1024;

interface ExecError {
  message?: string;
  code?: number | string;
  killed?: boolean;
  signal?: string;
}

export async function run(cmd: string, args: string[], opts: RunOptions = {}): Promise<RunResult> {
  const timeoutMs = opts.timeoutMs ?? 20_000;
  return await new Promise((resolve) => {
    execFile(
      cmd,
      args,
      {
        timeout: timeoutMs,
        maxBuffer: MAX_BUFFER,
        killSignal: "SIGKILL",
        env: opts.env ? { ...process.env, ...opts.env } : process.env,
        cwd: opts.cwd,
      },
      (error: ExecError | null, stdout: string, stderr: string) => {
        const timedOut = Boolean(error?.killed);
        const numericCode = typeof error?.code === "number" ? error.code : null;
        resolve({
          ok: !error,
          code: error ? numericCode : 0,
          signal: error?.signal,
          stdout: stdout ?? "",
          stderr: stderr || (error?.message ?? ""),
          timedOut,
        });
      },
    );
  });
}
