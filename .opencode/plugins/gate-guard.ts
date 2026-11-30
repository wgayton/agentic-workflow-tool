import type { Plugin } from "@opencode-ai/plugin";

/**
 * gate-guard.ts
 *
 * Enforces deterministic phase isolation inside OpenCode worktrees using the
 * canonical vocabulary (docs/04 §8):
 * - GATE_AUTHORING: may write `tests/gates/**` and `specs/**`; must NOT write `src/**`.
 * - IMPLEMENTATION (default): may write `src/**`; must NOT write `tests/gates/**` or `specs/**`.
 * - VERIFY: **read-only for every path** — gates/specs and `src/**` alike. Verification and
 *   the independent reviewer (which also runs under VERIFY) must not be able to change what
 *   they check. The reviewer's workspace is additionally mounted read-only by
 *   `scripts/sandbox/run_worktree_sandbox.sh`; this is the in-agent guard.
 *
 * PIPELINE_PHASE is normalised to lower case, so `GATE_AUTHORING` and
 * `gate_authoring` are both accepted. Unset means IMPLEMENTATION (fail-safe:
 * the most restrictive *agentic* phase for gate writes).
 */

const PROTECTED_GATE_PATHS = [
  /(^|\/)tests\/gates(\/|$)/,
  /(^|\/)specs(\/|$)/,
];

const PROTECTED_SRC_PATHS = [
  /(^|\/)src(\/|$)/,
];

function matchesAny(target: string, patterns: RegExp[]): boolean {
  const normalized = target.replace(/\\/g, "/");
  return patterns.some((re) => re.test(normalized));
}

export const GateGuardPlugin: Plugin = async ({ directory }) => {
  const rawPhase = process.env.PIPELINE_PHASE || "IMPLEMENTATION";
  const phase = rawPhase.toLowerCase();
  const gatePathsWritable = phase === "gate_authoring";
  const readOnlyPhase = phase === "verify";

  const blocked = (filePath: string, reason: string): Error =>
    new Error(
      `[gate-guard] Blocked write to "${filePath}" during PIPELINE_PHASE=${rawPhase}. ${reason}`,
    );

  const readonlyReason =
    "VERIFY is read-only for every path: verification and review must not change " +
    "what they check (the reviewer's workspace is also mounted read-only).";

  return {
    "tool.execute.before": async (input, output) => {
      const toolName = input.tool;
      const args = (output.args ?? {}) as Record<string, unknown>;

      // 1. Inspect file-modifying tools (write, edit, patch, multiedit, etc.)
      if (["write", "edit", "patch", "multiedit"].includes(toolName)) {
        const filePath = String(
          args.filePath ?? args.path ?? args.target_file ?? ""
        );

        if (readOnlyPhase) {
          throw blocked(filePath, readonlyReason);
        }
        if (!gatePathsWritable && matchesAny(filePath, PROTECTED_GATE_PATHS)) {
          throw blocked(
            filePath,
            "Deterministic gates under tests/gates/ and specs/ are immutable outside GATE_AUTHORING.",
          );
        }
        if (gatePathsWritable && matchesAny(filePath, PROTECTED_SRC_PATHS)) {
          throw blocked(filePath, "Only tests/gates/ and specs/ may be authored in the Red phase.");
        }
      }

      // 2. Inspect bash commands for shell-level tampering (rm, mv, cp, sed -i, >, tee)
      if (toolName === "bash") {
        const command = String(args.command ?? "");
        const isMutating =
          /(^|\s|;|&&|\|\|)(rm|mv|cp|chmod|chown|truncate|tee|sed\s+-i|perl\s+-i)\b/.test(
            command
          ) || /(>|>>)\s*[^\s&]+/.test(command);

        if (isMutating) {
          if (readOnlyPhase) {
            throw blocked(command, readonlyReason);
          }
          if (
            !gatePathsWritable &&
            (/(^|[\s/'"])tests\/gates(\/|[\s'"]|$)/.test(command) ||
              /(^|[\s/'"])specs(\/|[\s'"]|$)/.test(command))
          ) {
            throw blocked(
              command,
              "Deterministic gates under tests/gates/ and specs/ are immutable outside GATE_AUTHORING.",
            );
          }

          if (gatePathsWritable && /(^|[\s/'"])src(\/|[\s'"]|$)/.test(command)) {
            throw blocked(command, "Only tests/gates/ and specs/ may be authored in the Red phase.");
          }
        }
      }
    },
  };
};

export default GateGuardPlugin;