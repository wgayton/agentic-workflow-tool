#!/usr/bin/env bun
/**
 * podman-proxy MCP server — zero-dependency stdio JSON-RPC 2.0 (MCP).
 *
 * Lets the OpenCode harness manage name-based routing to rootless podman
 * services: Caddy site files (~/containers/caddy/sites/*.caddy) plus matching
 * /etc/hosts entries (via the root-owned sci-proxy helper).
 *
 * Registered in opencode.json under mcp.servers."podman-proxy" with
 * protocol "legacy" (classic initialize handshake, revisions <= 2025-11-25).
 * Unknown requests are answered with -32601 so capability probes fail fast.
 */
import { existsSync } from "node:fs";
import readline from "node:readline";
import * as config from "./lib/config";
import { journal } from "./lib/journal";
import * as caddy from "./lib/caddy";
import * as hosts from "./lib/hosts";
import * as podman from "./lib/podman";
import { run } from "./lib/shell";
import {
  ValidationError,
  normalizeHostname,
  parseTarget,
  validateIp,
  type Target,
} from "./lib/validate";

/* ------------------------------------------------------------------ types */

interface ToolDef {
  name: string;
  description: string;
  inputSchema: {
    type: "object";
    properties: Record<string, unknown>;
    required?: string[];
  };
}

type Handler = (args: Record<string, unknown>) => Promise<string>;

/* ------------------------------------------------------------------ tools */

const TOOLS: ToolDef[] = [
  {
    name: "proxy_status",
    description:
      "Report caddy container state, MCP-managed sites, /etc/hosts managed entries, and helper availability.",
    inputSchema: { type: "object", properties: {} },
  },
  {
    name: "proxy_list",
    description: "List MCP-managed Caddy site entries (hostname -> upstream).",
    inputSchema: { type: "object", properties: {} },
  },
  {
    name: "proxy_add",
    description:
      'Add a managed route: writes sites/<hostname>.caddy, adds a hosts entry (unless skip_hosts), validates and reloads caddy. hostname "searxng" becomes "searxng.' +
      config.SUFFIX_LABEL +
      '". target: "<container>[:<containerPort>]" or "<host>:<publishedPort>".',
    inputSchema: {
      type: "object",
      properties: {
        hostname: { type: "string", description: "single label or full name under the managed suffix" },
        target: { type: "string", description: "container name, container:port, or host:port" },
        tls: { type: "boolean", description: "serve https with the internal CA (default true, matching the existing Caddyfile idiom)" },
        skip_hosts: { type: "boolean", description: "do not add the /etc/hosts entry" },
        dry_run: { type: "boolean", description: "preview all actions without changing anything" },
      },
      required: ["hostname", "target"],
    },
  },
  {
    name: "proxy_update",
    description: "Update the upstream and/or TLS mode of an existing managed site, then reload.",
    inputSchema: {
      type: "object",
      properties: {
        hostname: { type: "string" },
        target: { type: "string", description: "new target; omit to keep the current upstream" },
        tls: { type: "boolean" },
        dry_run: { type: "boolean" },
      },
      required: ["hostname"],
    },
  },
  {
    name: "proxy_remove",
    description: "Remove a managed site (and its hosts entry by default), then reload.",
    inputSchema: {
      type: "object",
      properties: {
        hostname: { type: "string" },
        remove_hosts: { type: "boolean", description: "also remove the /etc/hosts entry (default true)" },
        dry_run: { type: "boolean" },
      },
      required: ["hostname"],
    },
  },
  {
    name: "proxy_reload",
    description: "Validate the Caddyfile and reload caddy (use after manual edits).",
    inputSchema: { type: "object", properties: {} },
  },
  {
    name: "hosts_list",
    description: "List entries inside the managed # BEGIN/END sci-proxy-mcp block of /etc/hosts.",
    inputSchema: { type: "object", properties: {} },
  },
  {
    name: "hosts_add",
    description:
      "Add a hosts entry (default 127.0.0.1) inside the managed block. Hostname must be under the managed suffix.",
    inputSchema: {
      type: "object",
      properties: {
        hostname: { type: "string" },
        ip: { type: "string", description: "default 127.0.0.1" },
        dry_run: { type: "boolean" },
      },
      required: ["hostname"],
    },
  },
  {
    name: "hosts_remove",
    description: "Remove a hostname from the managed /etc/hosts block.",
    inputSchema: {
      type: "object",
      properties: {
        hostname: { type: "string" },
        dry_run: { type: "boolean" },
      },
      required: ["hostname"],
    },
  },
  {
    name: "containers_list",
    description: "List rootless podman containers with state, networks, and published ports (for choosing targets).",
    inputSchema: {
      type: "object",
      properties: { all: { type: "boolean", description: "include stopped containers" } },
    },
  },
];

/* --------------------------------------------------------------- helpers */

function argString(args: Record<string, unknown>, key: string): string {
  const value = args[key];
  if (typeof value !== "string" || value.trim() === "") {
    throw new ValidationError(`missing or invalid argument "${key}"`);
  }
  return value.trim();
}

async function requireCaddyRunning(): Promise<void> {
  if (!(await caddy.caddyRunning())) {
    throw new Error(
      `caddy container "${config.CADDY_CONTAINER}" is not running. Start it with: systemctl --user start caddy (or run mcp/podman-proxy/scripts/install.sh)`,
    );
  }
}

interface UpstreamPlan {
  upstream: string;
  notes: string[];
}

/**
 * Resolve a target to a caddy upstream string.
 * - host:port on loopback is rewritten to the host gateway (caddy runs in a container).
 * - container/pod targets, in order of preference:
 *   1. shared netavark network with caddy  -> "<dnsName>:<port>"
 *   2. published host port                 -> "<gateway>:<hostPort>"
 *   3. connect caddy to the target network -> "<dnsName>:<port>"
 * Containers inside a pod share the pod netns and register under the POD's DNS
 * name (not the container name); network membership lives on the infra container.
 */
async function resolveUpstream(target: Target, connect: boolean): Promise<UpstreamPlan> {
  const notes: string[] = [];
  if (target.kind === "hostport") {
    if (target.host === "127.0.0.1" || target.host === "::1") {
      const gw = await podman.hostGateway();
      notes.push(`loopback target rewritten to ${gw} (reachable from the caddy container)`);
      return { upstream: `${gw}:${target.port}`, notes };
    }
    return { upstream: `${target.host}:${target.port}`, notes };
  }

  const info = await podman.getContainer(target.name);
  let dnsName = target.name;
  let networks: string[];
  let inPod = false;
  if (info) {
    const podName = await podman.containerPodName(target.name);
    if (podName) {
      inPod = true;
      dnsName = podName;
      networks = (await podman.podNetworks(podName)) ?? [];
      notes.push(`"${target.name}" is in pod "${podName}"; its DNS name is "${podName}"`);
    } else {
      networks = info.networks.length > 0 ? info.networks : await podman.inspectNetworks(target.name);
    }
  } else {
    const podNets = await podman.podNetworks(target.name);
    if (!podNets) {
      throw new Error(`container or pod "${target.name}" not found (see containers_list)`);
    }
    networks = podNets;
  }

  if (networks.includes("host")) {
    if (target.containerPort === undefined) {
      throw new Error(
        `host-networked target "${target.name}" needs an explicit port: target "${target.name}:<port>"`,
      );
    }
    const gw = await podman.hostGateway();
    notes.push(`"${target.name}" uses host networking; upstream via ${gw}`);
    return { upstream: `${gw}:${target.containerPort}`, notes };
  }

  const caddyNets = await podman.caddyNetworks();
  if (networks.some((n) => caddyNets.includes(n))) {
    const port = target.containerPort ?? info?.ports[0]?.containerPort ?? null;
    if (port === null) {
      throw new Error(`no port given for "${target.name}"; pass target as "${target.name}:<port>"`);
    }
    return { upstream: `${dnsName}:${port}`, notes };
  }

  const published = target.containerPort
    ? info?.ports.find((p) => p.containerPort === target.containerPort)
    : info?.ports[0];
  if (published) {
    const gw = await podman.hostGateway();
    notes.push(
      `"${dnsName}" shares no network with caddy; using its published host port ${published.hostPort} via ${gw}`,
    );
    return { upstream: `${gw}:${published.hostPort}`, notes };
  }

  const net = networks.find((n) => n !== "host" && n !== "none") ?? null;
  if (!net) {
    throw new Error(
      `"${dnsName}" is not attached to any named podman network and has no published ports. Recreate it with --network (e.g. web_net) or publish a port (-p), or give an explicit "<host>:<port>" target.`,
    );
  }
  if (inPod && target.containerPort === undefined) {
    throw new Error(`pod targets need an explicit port: target "${target.name}:<port>"`);
  }
  if (!connect) {
    notes.push(
      `caddy is not on network "${net}"; would run: podman network connect ${net} ${config.CADDY_CONTAINER}`,
    );
    return { upstream: `${dnsName}:${target.containerPort ?? 80}`, notes };
  }
  await podman.connectCaddyToNetwork(net);
  journal({
    tool: "proxy_add",
    action: "network-connect",
    status: "ok",
    detail: { network: net, container: config.CADDY_CONTAINER },
  });
  notes.push(`connected caddy to network "${net}" so "${dnsName}" resolves`);
  return { upstream: `${dnsName}:${target.containerPort ?? 80}`, notes };
}

async function verifyRoute(fqdn: string): Promise<string> {
  const https = await run(
    "curl",
    ["-sk", "-o", "/dev/null", "-w", "%{http_code}", "--resolve", `${fqdn}:443:127.0.0.1`, `https://${fqdn}/`],
    { timeoutMs: 15_000 },
  );
  const http = await run(
    "curl",
    ["-s", "-o", "/dev/null", "-w", "%{http_code}", "--resolve", `${fqdn}:80:127.0.0.1`, `http://${fqdn}/`],
    { timeoutMs: 15_000 },
  );
  return `route probe: https=${https.stdout.trim() || "000"} http=${http.stdout.trim() || "000"} (via curl --resolve against 127.0.0.1)`;
}

/* --------------------------------------------------------------- handlers */

const HANDLERS: Record<string, Handler> = {
  async proxy_status() {
    const running = await caddy.caddyRunning();
    const version = running ? await caddy.caddyVersion() : "(not running)";
    const sites = caddy.readSites();
    let hostsEntries: hosts.HostsEntry[] = [];
    let hostsError = "";
    try {
      hostsEntries = await hosts.hostsList();
    } catch (err) {
      hostsError = (err as Error).message;
    }
    const lines: string[] = [];
    lines.push(`caddy container: ${running ? `running (${version})` : `NOT running (start: systemctl --user start ${config.CADDY_CONTAINER})`}`);
    lines.push(`config root:     ${config.CADDY_DIR}`);
    lines.push(`managed suffix:  ${config.HOSTNAME_SUFFIX}`);
    lines.push(`journal:         ${config.JOURNAL_FILE}`);
    lines.push(`managed sites:   ${sites.length === 0 ? "(none)" : ""}`);
    for (const s of sites) {
      lines.push(`  - ${s.fqdn} -> ${s.upstream}${s.tls ? " (tls internal)" : ""} [${s.file}]`);
    }
    lines.push(`hosts entries:   ${hostsEntries.length === 0 ? "(none)" : ""}`);
    for (const h of hostsEntries) {
      lines.push(`  - ${h.ip} ${h.hostname}`);
    }
    if (hostsError) {
      lines.push("");
      lines.push(`hosts helper: UNAVAILABLE — ${hostsError}`);
    } else {
      lines.push("hosts helper: available");
    }
    return lines.join("\n");
  },

  async proxy_list() {
    const sites = caddy.readSites();
    if (sites.length === 0) return "no MCP-managed sites";
    return sites
      .map((s) => `${s.fqdn} -> ${s.upstream}${s.tls ? " (tls internal)" : ""} [${s.file}]`)
      .join("\n");
  },

  async proxy_add(args) {
    const fqdn = normalizeHostname(argString(args, "hostname"));
    const target = parseTarget(argString(args, "target"));
    const tls = args.tls === undefined ? config.DEFAULT_TLS : Boolean(args.tls);
    const skipHosts = Boolean(args.skip_hosts);
    const dryRun = Boolean(args.dry_run);

    const plan = await resolveUpstream(target, /* connect */ !dryRun);
    const content = caddy.renderSite(fqdn, plan.upstream, tls);
    const file = caddy.sitePath(fqdn);

    if (dryRun) {
      const lines = [
        "DRY RUN — no changes made.",
        `1. write ${file}:`,
        content,
        `2. ${skipHosts ? "(hosts entry skipped)" : `sudo -n ${config.HOSTS_HELPER} add ${config.DEFAULT_HOSTS_IP} ${fqdn}`}`,
        "3. caddy validate + reload (via podman exec)",
        ...plan.notes.map((n) => `note: ${n}`),
      ];
      journal({ tool: "proxy_add", action: "dry-run", status: "dry-run", detail: { fqdn, target } });
      return lines.join("\n");
    }

    await requireCaddyRunning();
    caddy.ensureLayout();
    if (existsSync(file)) {
      throw new Error(`site for ${fqdn} already exists (${file}); use proxy_update`);
    }
    await caddy.applySite(fqdn, content, "create");
    journal({ tool: "proxy_add", action: "site-created", status: "ok", detail: { fqdn, upstream: plan.upstream, tls } });

    let hostsNote = "(hosts entry skipped)";
    if (!skipHosts) {
      try {
        hostsNote = await hosts.hostsAdd(config.DEFAULT_HOSTS_IP, fqdn);
        journal({ tool: "proxy_add", action: "hosts-add", status: "ok", detail: { fqdn } });
      } catch (err) {
        journal({ tool: "proxy_add", action: "hosts-add", status: "error", detail: (err as Error).message });
        const probe = await verifyRoute(fqdn);
        return [
          `PARTIAL: caddy site ${fqdn} -> ${plan.upstream} is live, but the /etc/hosts entry failed.`,
          `hosts error: ${(err as Error).message}`,
          probe,
          "",
          "Retry the hosts step later with: hosts_add hostname=" + fqdn,
        ].join("\n");
      }
    }
    const probe = await verifyRoute(fqdn);
    return [
      `OK: ${fqdn} -> ${plan.upstream}${tls ? " (tls internal)" : ""}`,
      ...plan.notes.map((n) => `note: ${n}`),
      `hosts: ${hostsNote}`,
      probe,
    ].join("\n");
  },

  async proxy_update(args) {
    const fqdn = normalizeHostname(argString(args, "hostname"));
    const file = caddy.sitePath(fqdn);
    if (!existsSync(file)) {
      throw new Error(`no managed site for ${fqdn}; use proxy_add`);
    }
    const current = caddy.readSites().find((s) => s.fqdn === fqdn);
    const tls = args.tls === undefined ? (current?.tls ?? config.DEFAULT_TLS) : Boolean(args.tls);
    let upstream = current?.upstream ?? "";
    const notes: string[] = [];
    if (args.target !== undefined) {
      const plan = await resolveUpstream(parseTarget(argString(args, "target")), /* connect */ !args.dry_run);
      upstream = plan.upstream;
      notes.push(...plan.notes);
    }
    if (!upstream) throw new Error(`could not determine upstream for ${fqdn}`);
    const content = caddy.renderSite(fqdn, upstream, tls);
    if (args.dry_run) {
      journal({ tool: "proxy_update", action: "dry-run", status: "dry-run", detail: { fqdn, upstream, tls } });
      return `DRY RUN — no changes made.\n1. write ${file}:\n${content}\n2. caddy validate + reload`;
    }
    await requireCaddyRunning();
    await caddy.applySite(fqdn, content, "update");
    journal({ tool: "proxy_update", action: "site-updated", status: "ok", detail: { fqdn, upstream, tls } });
    const probe = await verifyRoute(fqdn);
    return [`OK: ${fqdn} -> ${upstream}${tls ? " (tls internal)" : ""}`, ...notes.map((n) => `note: ${n}`), probe].join("\n");
  },

  async proxy_remove(args) {
    const fqdn = normalizeHostname(argString(args, "hostname"));
    const removeHosts = args.remove_hosts === undefined ? true : Boolean(args.remove_hosts);
    const dryRun = Boolean(args.dry_run);
    const file = caddy.sitePath(fqdn);
    if (!dryRun) {
      await requireCaddyRunning();
    }
    if (dryRun) {
      journal({ tool: "proxy_remove", action: "dry-run", status: "dry-run", detail: { fqdn } });
      return `DRY RUN — no changes made.\n1. delete ${file}\n2. caddy validate + reload${removeHosts ? `\n3. sudo -n ${config.HOSTS_HELPER} remove ${fqdn}` : ""}`;
    }
    await caddy.applySite(fqdn, "", "delete");
    journal({ tool: "proxy_remove", action: "site-removed", status: "ok", detail: { fqdn } });
    let hostsNote = "(hosts entry left in place)";
    if (removeHosts) {
      try {
        hostsNote = await hosts.hostsRemove(fqdn);
        journal({ tool: "proxy_remove", action: "hosts-remove", status: "ok", detail: { fqdn } });
      } catch (err) {
        hostsNote = `FAILED to remove hosts entry: ${(err as Error).message}`;
      }
    }
    return `OK: removed site ${fqdn}\nhosts: ${hostsNote}`;
  },

  async proxy_reload() {
    await requireCaddyRunning();
    caddy.ensureLayout();
    await caddy.validateAndReload();
    journal({ tool: "proxy_reload", action: "reloaded", status: "ok", detail: {} });
    return "OK: caddy config validated and reloaded";
  },

  async hosts_list() {
    const entries = await hosts.hostsList();
    if (entries.length === 0) return "no entries in the managed hosts block";
    return entries.map((e) => `${e.ip}\t${e.hostname}`).join("\n");
  },

  async hosts_add(args) {
    const fqdn = normalizeHostname(argString(args, "hostname"));
    const ip = validateIp(typeof args.ip === "string" ? args.ip : config.DEFAULT_HOSTS_IP);
    if (args.dry_run) {
      journal({ tool: "hosts_add", action: "dry-run", status: "dry-run", detail: { fqdn, ip } });
      return `DRY RUN — no changes made.\nsudo -n ${config.HOSTS_HELPER} add ${ip} ${fqdn}`;
    }
    const out = await hosts.hostsAdd(ip, fqdn);
    journal({ tool: "hosts_add", action: "added", status: "ok", detail: { fqdn, ip } });
    return `OK: ${out}`;
  },

  async hosts_remove(args) {
    const fqdn = normalizeHostname(argString(args, "hostname"));
    if (args.dry_run) {
      journal({ tool: "hosts_remove", action: "dry-run", status: "dry-run", detail: { fqdn } });
      return `DRY RUN — no changes made.\nsudo -n ${config.HOSTS_HELPER} remove ${fqdn}`;
    }
    const out = await hosts.hostsRemove(fqdn);
    journal({ tool: "hosts_remove", action: "removed", status: "ok", detail: { fqdn } });
    return `OK: ${out}`;
  },

  async containers_list(args) {
    const all = Boolean(args.all);
    const list = await podman.listContainers(all);
    if (list.length === 0) return "no containers";
    return list
      .map((c) => {
        const ports = c.ports.map((p) => `${p.hostIp || "0.0.0.0"}:${p.hostPort}->${p.containerPort}/${p.protocol}`).join(", ");
        return `${c.name}\t${c.state}\t${c.image}\tnetworks=[${c.networks.join(",")}] ports=[${ports}]`;
      })
      .join("\n");
  },
};

/* ----------------------------------------------------------- JSON-RPC I/O */

function send(message: unknown): void {
  process.stdout.write(JSON.stringify(message) + "\n");
}

function toolResult(id: unknown, text: string, isError = false): void {
  send({
    jsonrpc: "2.0",
    id,
    result: { content: [{ type: "text", text }], ...(isError ? { isError: true } : {}) },
  });
}

async function dispatchRequest(id: unknown, method: string, params: Record<string, unknown>): Promise<void> {
  switch (method) {
    case "initialize": {
      const requested = params.protocolVersion;
      send({
        jsonrpc: "2.0",
        id,
        result: {
          protocolVersion: typeof requested === "string" ? requested : "2025-06-18",
          capabilities: { tools: {} },
          serverInfo: { name: config.SERVER_NAME, version: config.SERVER_VERSION },
          instructions:
            "Manage name-based routing to rootless podman services: Caddy site entries + /etc/hosts entries under the managed suffix. " +
            "Start with proxy_status. All mutators accept dry_run=true. Entries use the ." +
            config.SUFFIX_LABEL +
            " suffix.",
        },
      });
      return;
    }
    case "ping":
      send({ jsonrpc: "2.0", id, result: {} });
      return;
    case "tools/list":
      send({ jsonrpc: "2.0", id, result: { tools: TOOLS } });
      return;
    case "resources/list":
      send({ jsonrpc: "2.0", id, result: { resources: [] } });
      return;
    case "prompts/list":
      send({ jsonrpc: "2.0", id, result: { prompts: [] } });
      return;
    case "tools/call": {
      const name = typeof params.name === "string" ? params.name : "";
      const args = (params.arguments ?? {}) as Record<string, unknown>;
      const handler = HANDLERS[name];
      if (!handler) {
        send({
          jsonrpc: "2.0",
          id,
          error: { code: -32602, message: `Unknown tool: ${name || "(missing)"}` },
        });
        return;
      }
      try {
        const text = await handler(args);
        toolResult(id, text);
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        journal({ tool: name, action: "call", status: "error", detail: message });
        toolResult(id, `ERROR: ${message}`, true);
      }
      return;
    }
    default:
      send({
        jsonrpc: "2.0",
        id,
        error: { code: -32601, message: `Method not supported: ${method}` },
      });
  }
}

const rl = readline.createInterface({ input: process.stdin, terminal: false });
let queue: Promise<void> = Promise.resolve();

rl.on("line", (line) => {
  const trimmed = line.trim();
  if (trimmed === "") return;
  let message: {
    jsonrpc?: string;
    id?: unknown;
    method?: unknown;
    params?: Record<string, unknown>;
  };
  try {
    message = JSON.parse(trimmed);
  } catch {
    send({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } });
    return;
  }
  if (typeof message.method !== "string") return;
  if (message.id === undefined || message.id === null) return; // notification: ignore
  const { id, method, params } = message;
  queue = queue
    .then(() => dispatchRequest(id, method, params ?? {}))
    .catch((err) => {
      send({
        jsonrpc: "2.0",
        id,
        error: { code: -32603, message: err instanceof Error ? err.message : String(err) },
      });
    });
});

rl.on("close", () => {
  // Drain in-flight tool calls before exiting so piped/EOF sessions still
  // receive every response.
  void queue.then(() => process.exit(0));
});
rl.on("SIGINT", () => process.exit(0));

process.stderr.write(`[podman-proxy] MCP server ${config.SERVER_VERSION} ready (suffix ${config.HOSTNAME_SUFFIX})\n`);
