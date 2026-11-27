import type { Plugin } from "@opencode-ai/plugin";

/**
 * gate-guard.ts
 *
 * Enforces deterministic phase isolation inside OpenCode worktrees:
 * - During PIPELINE_PHASE=implement (default), blocks all write/edit/patch/bash
 *   modifications targeting `tests/gates/**` or `specs/**`.
 * - During PIPELINE_PHASE=gate_authoring, allows editing `tests/gates/**` and `specs/**`
 *   while blocking modifications to `src/**`.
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
  const phase = (process.env.PIPELINE_PHASE || "implement").toLowerCase();

  return {
    "tool.execute.before": async (input, output) => {
      const toolName = input.tool;
      const args = (output.args ?? {}) as Record<string, unknown>;

      // 1. Inspect file-modifying tools (write, edit, patch, multiedit, etc.)
      if (["write", "edit", "patch", "multiedit"].includes(toolName)) {
        const filePath = String(
          args.filePath ?? args.path ?? args.target_file ?? ""
        );

        if (phase === "implement" && matchesAny(filePath, PROTECTED_GATE_PATHS)) {
          throw new Error(
            `[gate-guard] Blocked write to "${filePath}" during PIPELINE_PHASE=implement. ` +
              `Deterministic gates under tests/gates/ and specs/ are immutable during implementation.`
          );
        }

        if (phase === "gate_authoring" && matchesAny(filePath, PROTECTED_SRC_PATHS)) {
          throw new Error(
            `[gate-guard] Blocked write to "${filePath}" during PIPELINE_PHASE=gate_authoring. ` +
              `Only tests/gates/ and specs/ may be authored in the Red phase.`
          );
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
          if (
            phase === "implement" &&
            (/(^|[\s/'"])tests\/gates(\/|[\s'"]|$)/.test(command) ||
              /(^|[\s/'"])specs(\/|[\s'"]|$)/.test(command))
          ) {
            throw new Error(
              `[gate-guard] Blocked mutating bash command targeting tests/gates/ or specs/ ` +
                `in worktree "${directory}" during PIPELINE_PHASE=implement.`
            );
          }

          if (
            phase === "gate_authoring" &&
            /(^|[\s/'"])src(\/|[\s'"]|$)/.test(command)
          ) {
            throw new Error(
              `[gate-guard] Blocked mutating bash command targeting src/ ` +
                `during PIPELINE_PHASE=gate_authoring.`
            );
          }
        }
      }
    },
  };
};

export default GateGuardPlugin;
