/**
 * Static host for the built kanban bundle (`bun run build:web` then `serve:web`).
 *
 * Deliberately dependency-free: the UI is a projection client, so the only thing
 * that must be served is the bundle plus the injected base URL. Bind to loopback;
 * the dispatch API it talks to is loopback/Caddy-only by design (docs/08 §9).
 */

import { readdir, stat } from "node:fs/promises";
import { extname, join, normalize } from "node:path";

const ROOT = new URL("./dist", import.meta.url).pathname;
const PORT = Number(process.env.KANBAN_PORT ?? 8788);

const TYPES: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
};

const server = Bun.serve({
  port: PORT,
  hostname: "127.0.0.1",
  async fetch(request) {
    const url = new URL(request.url);
    const requested = normalize(url.pathname).replace(/^(\.\.[/\\])+/, "");
    const candidates = [join(ROOT, requested), join(ROOT, requested, "index.html"), join(ROOT, "index.html")];

    for (const candidate of candidates) {
      const info = await stat(candidate).catch(() => null);
      if (info?.isFile()) {
        return new Response(Bun.file(candidate), {
          headers: { "Content-Type": TYPES[extname(candidate)] ?? "application/octet-stream" },
        });
      }
    }
    return new Response("not found", { status: 404 });
  },
});

console.log(`kanban board on http://127.0.0.1:${server.port} (serving ${ROOT})`);
void readdir;