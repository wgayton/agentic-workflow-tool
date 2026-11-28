/** Caddy site-file management + in-container validate/reload with rollback. */
import {
  appendFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  renameSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import path from "node:path";
import { CADDY_CONFIG_IN_CONTAINER, CADDY_CONTAINER, CADDYFILE, HOSTNAME_SUFFIX, PODMAN, SITES_DIR } from "./config";
import { run } from "./shell";

export interface SiteEntry {
  file: string;
  fqdn: string;
  upstream: string;
  tls: boolean;
}

const SITE_RE = /^(?:https?:\/\/)?([a-z0-9][a-z0-9.-]+)\s*\{/;

function defaultCaddyfileBody(): string {
  return `{
    auto_https disable_redirects
}

http://*${HOSTNAME_SUFFIX} {
    redir https://{host}{uri}
}

# BEGIN sci-proxy-mcp (added by podman-proxy MCP)
import sites/*.caddy
# END sci-proxy-mcp
`;
}

/** Create sites/ dir and guarantee the main Caddyfile imports it (idempotent). */
export function ensureLayout(): void {
  mkdirSync(SITES_DIR, { recursive: true });
  if (!existsSync(CADDYFILE)) {
    writeFileSync(CADDYFILE, defaultCaddyfileBody());
    return;
  }
  const text = readFileSync(CADDYFILE, "utf8");
  if (!/^import\s+sites\/\*\.caddy/m.test(text)) {
    appendFileSync(
      CADDYFILE,
      "\n# BEGIN sci-proxy-mcp (added by podman-proxy MCP)\nimport sites/*.caddy\n# END sci-proxy-mcp\n",
    );
  }
}

export function sitePath(fqdn: string): string {
  return path.join(SITES_DIR, fqdn + ".caddy");
}

export function renderSite(fqdn: string, upstream: string, tls: boolean): string {
  return [
    `${tls ? "https://" : ""}${fqdn} {`,
    ...(tls ? ["\ttls internal"] : []),
    `\treverse_proxy ${upstream}`,
    "}",
    "",
  ].join("\n");
}

/** Parse MCP-managed site files; files without a site block (e.g. comments-only) are skipped. */
export function readSites(): SiteEntry[] {
  if (!existsSync(SITES_DIR)) return [];
  const out: SiteEntry[] = [];
  for (const file of readdirSync(SITES_DIR).sort()) {
    if (!file.endsWith(".caddy")) continue;
    const text = readFileSync(path.join(SITES_DIR, file), "utf8");
    const site = SITE_RE.exec(text);
    if (!site) continue;
    const proxy = /reverse_proxy\s+(\S+)/.exec(text);
    out.push({
      file,
      fqdn: site[1],
      upstream: proxy?.[1] ?? "(unparsed)",
      tls: /^\s*tls\s+internal\s*$/m.test(text),
    });
  }
  return out;
}

export async function caddyRunning(): Promise<boolean> {
  const r = await run(PODMAN, ["inspect", "--format", "{{.State.Running}}", CADDY_CONTAINER]);
  return r.ok && r.stdout.trim() === "true";
}

export async function caddyVersion(): Promise<string> {
  const r = await run(PODMAN, ["exec", CADDY_CONTAINER, "caddy", "version"]);
  return r.ok ? r.stdout.trim().split("\n")[0] : "(not running)";
}

export async function validateAndReload(): Promise<void> {
  const v = await run(
    PODMAN,
    ["exec", CADDY_CONTAINER, "caddy", "validate", "--config", CADDY_CONFIG_IN_CONTAINER, "--adapter", "caddyfile"],
    { timeoutMs: 30_000 },
  );
  if (!v.ok) {
    const tail = (v.stderr || v.stdout).trim().split("\n").slice(-8).join("\n");
    throw new Error(`caddy validate failed:\n${tail}`);
  }
  const r = await run(
    PODMAN,
    ["exec", CADDY_CONTAINER, "caddy", "reload", "--config", CADDY_CONFIG_IN_CONTAINER, "--adapter", "caddyfile"],
    { timeoutMs: 30_000 },
  );
  if (!r.ok) {
    const tail = (r.stderr || r.stdout).trim().split("\n").slice(-8).join("\n");
    throw new Error(`caddy reload failed:\n${tail}`);
  }
}

/**
 * Create/update/delete a site file, then validate + reload.
 * On any caddy failure the previous file state is restored and reloaded.
 */
export async function applySite(
  fqdn: string,
  content: string,
  mode: "create" | "update" | "delete",
): Promise<void> {
  const file = sitePath(fqdn);
  const previous = existsSync(file) ? readFileSync(file, "utf8") : null;
  try {
    if (mode === "delete") {
      if (previous === null) {
        throw new Error(`no site file for ${fqdn}`);
      }
      unlinkSync(file);
    } else {
      const tmp = file + ".tmp";
      writeFileSync(tmp, content);
      renameSync(tmp, file);
    }
    await validateAndReload();
  } catch (err) {
    try {
      if (previous === null) {
        if (existsSync(file)) unlinkSync(file);
      } else {
        writeFileSync(file, previous);
      }
      await validateAndReload();
    } catch {
      /* report the original error; rollback issues surface in status */
    }
    throw err;
  }
}
