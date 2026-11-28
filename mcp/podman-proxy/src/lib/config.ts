/**
 * Runtime configuration for the podman-proxy MCP server.
 * Every path can be overridden via environment variables so the same server
 * works across lab machines without code changes.
 */
import os from "node:os";
import path from "node:path";

function envOr(name: string, fallback: string): string {
  const value = process.env[name];
  return value && value.trim() !== "" ? value.trim() : fallback;
}

export const HOME = os.homedir();

/** Root of the Caddy config tree (mounted into the caddy container at /etc/caddy). */
export const CADDY_DIR = envOr("SCI_PROXY_CADDY_DIR", path.join(HOME, "containers", "caddy"));

/** Directory of MCP-managed per-hostname site files, imported by the main Caddyfile. */
export const SITES_DIR = envOr("SCI_PROXY_SITES_DIR", path.join(CADDY_DIR, "sites"));

/** Main Caddyfile path on the host. */
export const CADDYFILE = envOr("SCI_PROXY_CADDYFILE", path.join(CADDY_DIR, "Caddyfile"));

/** Caddyfile path inside the container (matches the caddy.container quadlet mount). */
export const CADDY_CONFIG_IN_CONTAINER = "/etc/caddy/Caddyfile";

/** Name of the caddy container (quadlet ContainerName=). */
export const CADDY_CONTAINER = envOr("SCI_PROXY_CONTAINER", "caddy");

/** Managed hostname suffix, always dot-prefixed (default: RFC 8375 home network suffix). */
function normalizeSuffix(raw: string): string {
  const cleaned = raw.trim().toLowerCase().replace(/^\.+/, "");
  return "." + cleaned;
}

export const HOSTNAME_SUFFIX = normalizeSuffix(envOr("SCI_PROXY_SUFFIX", "home.arpa"));
export const SUFFIX_LABEL = HOSTNAME_SUFFIX.slice(1);

/** Root-owned hosts helper installed by `install.sh --sudo`. */
export const HOSTS_HELPER = envOr(
  "SCI_PROXY_HOSTS_HELPER",
  "/usr/local/lib/sci-proxy/hosts-helper",
);

/** Journal + state directory. */
export const STATE_DIR = envOr(
  "SCI_PROXY_STATE_DIR",
  path.join(HOME, ".local", "state", "sci-proxy"),
);
export const JOURNAL_FILE = path.join(STATE_DIR, "journal.jsonl");

/** Default address for hosts entries (the caddy container publishes 80/443 on loopback). */
export const DEFAULT_HOSTS_IP = "127.0.0.1";

/** Default TLS mode for generated sites; matches the existing Caddyfile idiom. */
export const DEFAULT_TLS = envOr("SCI_PROXY_DEFAULT_TLS", "true") === "true";

/** podman binary to shell out to. */
export const PODMAN = envOr("SCI_PROXY_PODMAN", "podman");

export const SERVER_NAME = "podman-proxy";
export const SERVER_VERSION = "0.1.0";
