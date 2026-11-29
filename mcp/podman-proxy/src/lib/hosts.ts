/** /etc/hosts management through the root-owned helper (sudoers-scoped). */
import { HOSTS_HELPER } from "./config";
import { run } from "./shell";

export interface HostsEntry {
  ip: string;
  hostname: string;
}

export const HELPER_SETUP_HINT = [
  "The privileged hosts helper is not installed yet. One-time setup (prompts for your password):",
  "  cd " + "<repo-root> && bash mcp/podman-proxy/scripts/install.sh --sudo",
  "It installs /usr/local/lib/sci-proxy/hosts-helper (root:root 0755), the suffix",
  "allowlist, and a sudoers drop-in granting NOPASSWD for that script only.",
].join("\n");

async function helper(args: string[]): Promise<string> {
  const r = await run("sudo", ["-n", HOSTS_HELPER, ...args], { timeoutMs: 15_000 });
  if (r.ok) return r.stdout;
  const err = (r.stderr || r.stdout || "").trim();
  if (/password is required|not allowed to execute|no askpass|user is not allowed/i.test(err)) {
    throw new Error(`hosts helper requires one-time setup:\n${HELPER_SETUP_HINT}\n(raw: ${err})`);
  }
  throw new Error(`hosts-helper ${args[0]} failed: ${err || `exit ${r.code}`}`);
}

export async function hostsList(): Promise<HostsEntry[]> {
  const out = await helper(["list"]);
  return out
    .split("\n")
    .filter((line) => line.trim() !== "")
    .map((line) => {
      const [ip, hostname] = line.trim().split(/\s+/);
      return { ip, hostname };
    });
}

export async function hostsAdd(ip: string, hostname: string): Promise<string> {
  return (await helper(["add", ip, hostname])).trim();
}

export async function hostsRemove(hostname: string): Promise<string> {
  return (await helper(["remove", hostname])).trim();
}
