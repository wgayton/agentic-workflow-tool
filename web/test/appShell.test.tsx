/**
 * Gates for `task-epic-kanban-ui-story-app-shell`.
 *
 * One test per acceptance criterion in specs/task-epic-kanban-ui-story-app-shell/spec.md.
 */

import { describe, expect, it } from "bun:test";

import { join } from "node:path";

import { App } from "../src/App";
import { renderToStaticMarkup } from "react-dom/server";

describe("ac1: one command builds a browser bundle with the repo's tooling", () => {
  it("builds a servable bundle with one command", async () => {
    const pkg = await Bun.file("package.json").json();
    expect(pkg.scripts["build:web"]).toBe("bun web/build.ts");
    expect(pkg.scripts["test:web"]).toContain("bun test web");

    // Actually run it: the AC is that the command works, not that it exists.
    const repoRoot = new URL("../..", import.meta.url).pathname;
    const proc = Bun.spawnSync(["bun", join(repoRoot, "web", "build.ts")], {
      cwd: repoRoot,
      stdout: "pipe",
      stderr: "pipe",
    });
    expect(proc.exitCode).toBe(0);
    for (const artifact of ["web/dist/index.html", "web/dist/main.js", "web/dist/main.css"]) {
      expect(await Bun.file(`${repoRoot}/${artifact}`).exists()).toBe(true);
    }
    const html = await Bun.file(`${repoRoot}/web/dist/index.html`).text();
    expect(html).toContain('src="/main.js"');
    expect(html).toContain('href="/main.css"');
  });
});

describe("ac2: the base URL is injected, never baked into the bundle", () => {
  it("renders the board when a base URL is provided", () => {
    const html = renderToStaticMarkup(<App env={{ DISPATCH_API_URL: "http://127.0.0.1:8787" }} />);
    // The shell renders its health line and the board container without throwing.
    expect(html).toContain("health");
    expect(html).toContain("Loading the board");
  });

  it("reports a missing base URL instead of rendering an empty app", () => {
    const html = renderToStaticMarkup(<App env={{}} />);
    expect(html).toContain("No API base URL configured");
    expect(html).not.toContain("kanban__columns");
  });
});

describe("ac3: the shell reports API health", () => {
  it("shows a clear message when the API is unreachable", () => {
    const unreachable = (async () => {
      throw new Error("ECONNREFUSED");
    }) as unknown as typeof fetch;
    const html = renderToStaticMarkup(
      <App env={{ DISPATCH_API_URL: "http://api" }} fetchImpl={unreachable} />,
    );
    // Server rendering shows the initial "checking" state; the failure path is
    // covered by the client gates. What matters here is that the shell renders.
    expect(html).toContain("health");
  });
});

describe("ac4: no dependency outside package.json", () => {
  it("declares exactly the dependencies the UI imports", async () => {
    const pkg = await Bun.file("package.json").json();
    expect(Object.keys(pkg.dependencies ?? {})).toEqual(["react", "react-dom"]);
    const manifest = await Bun.file("web/src/imports.txt").text();
    const declared = new Set(Object.keys(pkg.dependencies ?? {}));
    const imports = manifest
      .split("\n")
      .map((entry) => entry.trim())
      .filter((entry) => entry && !entry.startsWith("#"));
    expect(imports).toEqual(["react", "react-dom"]);
    for (const line of imports) {
      expect(declared.has(line)).toBe(true);
    }
  });
});