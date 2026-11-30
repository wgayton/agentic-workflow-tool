import { describe, expect, it } from "bun:test";
import { GateGuardPlugin } from "../../.opencode/plugins/gate-guard";

type Hook = (input: { tool: string }, output: { args?: unknown }) => Promise<void>;

async function hookFor(phase: string | undefined, directory = "/wt"): Promise<Hook> {
  if (phase === undefined) {
    delete process.env.PIPELINE_PHASE;
  } else {
    process.env.PIPELINE_PHASE = phase;
  }
  const plugin = await GateGuardPlugin({ directory } as never);
  const hooks = plugin as unknown as Record<string, Hook>;
  return hooks["tool.execute.before"] as Hook;
}

describe("gate-guard phase vocabulary", () => {
  it("blocks gate writes during IMPLEMENTATION (default) and VERIFY", async () => {
    for (const phase of [undefined, "IMPLEMENTATION", "VERIFY", "implement", "verify"]) {
      const hook = await hookFor(phase);
      await expect(
        hook({ tool: "write" }, { args: { filePath: "tests/gates/test_x.py" } }),
      ).rejects.toThrow(/gate-guard/);
      await expect(
        hook({ tool: "edit" }, { args: { filePath: "specs/gate_contract.json" } }),
      ).rejects.toThrow(/gate-guard/);
    }
  });

  it("allows gate/spec writes only during GATE_AUTHORING", async () => {
    for (const phase of ["GATE_AUTHORING", "gate_authoring"]) {
      const hook = await hookFor(phase);
      await expect(
        hook({ tool: "write" }, { args: { filePath: "tests/gates/test_x.py" } }),
      ).resolves.toBeUndefined();
      await expect(hook({ tool: "write" }, { args: { filePath: "src/x.py" } })).rejects.toThrow(
        /gate-guard/,
      );
    }
  });

  it("allows src writes during IMPLEMENTATION", async () => {
    const hook = await hookFor("IMPLEMENTATION");
    await expect(
      hook({ tool: "write" }, { args: { filePath: "src/models/ode_stepper.py" } }),
    ).resolves.toBeUndefined();
  });

  it("blocks shell tampering with gates outside GATE_AUTHORING", async () => {
    const hook = await hookFor("IMPLEMENTATION");
    await expect(
      hook({ tool: "bash" }, { args: { command: "sed -i 's/a/b/' tests/gates/test_x.py" } }),
    ).rejects.toThrow(/gate-guard/);
    await expect(
      hook({ tool: "bash" }, { args: { command: "rm -rf specs/gate_contract.json" } }),
    ).rejects.toThrow(/gate-guard/);
  });

  it("makes VERIFY read-only for every path (reviewer cannot change what it reviews)", async () => {
    for (const phase of ["VERIFY", "verify"]) {
      const hook = await hookFor(phase);
      for (const target of ["src/models/ode_stepper.py", "README.md", "src/notes.txt"]) {
        await expect(hook({ tool: "write" }, { args: { filePath: target } })).rejects.toThrow(
          /gate-guard/,
        );
        await expect(hook({ tool: "edit" }, { args: { filePath: target } })).rejects.toThrow(
          /gate-guard/,
        );
      }
      await expect(
        hook({ tool: "bash" }, { args: { command: "echo x > src/solver.py" } }),
      ).rejects.toThrow(/gate-guard/);
      await expect(hook({ tool: "bash" }, { args: { command: "rm src/solver.py" } })).rejects.toThrow(
        /gate-guard/,
      );
    }
  });

  it("still allows non-mutating bash during VERIFY (pytest/ruff/mypy)", async () => {
    const hook = await hookFor("VERIFY");
    await expect(
      hook({ tool: "bash" }, { args: { command: "python -m pytest tests/gates/ -q" } }),
    ).resolves.toBeUndefined();
    await expect(
      hook({ tool: "bash" }, { args: { command: "ruff check src/ tests/" } }),
    ).resolves.toBeUndefined();
  });

  it("names the read-only reason during VERIFY", async () => {
    const hook = await hookFor("VERIFY");
    await expect(hook({ tool: "write" }, { args: { filePath: "src/solver.py" } })).rejects.toThrow(
      /read-only/,
    );
  });
});
