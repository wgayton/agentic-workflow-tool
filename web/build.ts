/**
 * Build the kanban bundle: `bun run build:web`.
 *
 * One command produces a servable `web/dist/` (bundle + css + an index.html that
 * references them), using the repo's existing tooling and no extra dependencies.
 * Paths resolve from this file's location, so the build works from any cwd.
 */

import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";

const WEB_DIR = new URL(".", import.meta.url).pathname;
const OUT_DIR = join(WEB_DIR, "dist");
const ENTRY = join(WEB_DIR, "src", "main.tsx");

const INDEX_HTML = `<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>Dispatch board — kanban projection</title>
    <link rel="stylesheet" href="/main.css" />
  </head>
  <body>
    <div id="root"></div>
    <script type="module" src="/main.js"></script>
  </body>
</html>
`;

async function main(): Promise<number> {
  await mkdir(OUT_DIR, { recursive: true });
  const proc = Bun.spawn(
    ["bun", "build", ENTRY, "--outdir", OUT_DIR, "--target", "browser", "--minify"],
    { stdout: "inherit", stderr: "inherit" },
  );
  const code = await proc.exited;
  if (code !== 0) {
    console.error("[build] bun build failed");
    return code;
  }
  await writeFile(join(OUT_DIR, "index.html"), INDEX_HTML, "utf-8");
  console.log(`[build] ${OUT_DIR}/index.html, main.js, main.css written`);
  return 0;
}

process.exit(await main());