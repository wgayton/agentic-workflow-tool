/** Read-only podman inspection + the one mutation the proxy needs (network connect). */
import { CADDY_CONTAINER, PODMAN } from "./config";
import { run } from "./shell";

export interface PortMapping {
  hostIp: string;
  hostPort: number;
  containerPort: number;
  protocol: string;
}

export interface ContainerInfo {
  name: string;
  image: string;
  state: string;
  networks: string[];
  ports: PortMapping[];
}

interface PsEntry {
  Names?: string[];
  Image?: string;
  State?: string | { string?: string };
  Networks?: string[];
  Ports?: Array<{
    host_ip?: string;
    host_port?: number | string;
    container_port?: number | string;
    protocol?: string;
  }>;
}

function toPort(p: NonNullable<PsEntry["Ports"]>[number]): PortMapping | null {
  const hostPort = Number(p.host_port);
  const containerPort = Number(p.container_port);
  if (!Number.isInteger(hostPort) || !Number.isInteger(containerPort)) return null;
  return {
    hostIp: p.host_ip ?? "",
    hostPort,
    containerPort,
    protocol: p.protocol ?? "tcp",
  };
}

export async function listContainers(all: boolean): Promise<ContainerInfo[]> {
  const args = ["ps", "--format", "json"];
  if (all) args.push("-a");
  const r = await run(PODMAN, args);
  if (!r.ok) {
    throw new Error(`podman ps failed: ${r.stderr.trim() || `exit ${r.code}`}`);
  }
  let entries: PsEntry[] = [];
  try {
    const parsed = JSON.parse(r.stdout || "[]");
    entries = Array.isArray(parsed) ? parsed : [parsed];
  } catch {
    // Some podman versions emit newline-delimited JSON objects.
    for (const line of r.stdout.split("\n")) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      try {
        entries.push(JSON.parse(trimmed) as PsEntry);
      } catch {
        /* skip malformed line */
      }
    }
  }
  const mapped = entries.map((e) => ({
    name: e.Names?.[0] ?? "(unknown)",
    image: e.Image ?? "",
    state: typeof e.State === "string" ? e.State : (e.State?.string ?? "unknown"),
    networks: e.Networks ?? [],
    ports: (e.Ports ?? []).map(toPort).filter((p): p is PortMapping => p !== null),
  }));
  // ps --format json does not always carry Networks; fill in via inspect.
  await Promise.all(
    mapped.map(async (c, i) => {
      if (c.networks.length === 0 && c.name !== "(unknown)") {
        mapped[i].networks = await inspectNetworks(c.name);
      }
    }),
  );
  return mapped;
}

export async function getContainer(name: string): Promise<ContainerInfo | null> {
  const all = await listContainers(true);
  return all.find((c) => c.name === name) ?? null;
}

/**
 * Netavark network membership of a container. Netavark-attached containers
 * (including pod infra containers) expose NetworkSettings.Networks; podman 6
 * pasta-mode containers have it null, so membership is derived by scanning
 * networks. Returns [] for pasta/slirp containers on no named network.
 */
export async function inspectNetworks(name: string): Promise<string[]> {
  const modeR = await run(PODMAN, ["inspect", "--format", "{{.HostConfig.NetworkMode}}", name]);
  if (modeR.ok && modeR.stdout.trim() === "host") return ["host"];
  const mapR = await run(
    PODMAN,
    ["inspect", "--format", "{{range $k, $_ := .NetworkSettings.Networks}}{{$k}} {{end}}", name],
  );
  if (mapR.ok) {
    const nets = mapR.stdout.trim().split(/\s+/).filter(Boolean);
    if (nets.length > 0) return nets;
  }
  const ls = await run(PODMAN, ["network", "ls", "--format", "{{.Name}}"]);
  if (!ls.ok) return [];
  const members: string[] = [];
  for (const net of ls.stdout.trim().split("\n").filter(Boolean)) {
    const ins = await run(
      PODMAN,
      ["network", "inspect", "--format", "{{range .Containers}}{{.Name}} {{end}}", net],
    );
    if (ins.ok && ins.stdout.split(/\s+/).includes(name)) {
      members.push(net);
    }
  }
  return members;
}

export async function containerIsRunning(name: string): Promise<boolean> {
  const r = await run(PODMAN, ["inspect", "--format", "{{.State.Running}}", name]);
  return r.ok && r.stdout.trim() === "true";
}

/**
 * Pod name a container belongs to ("" if standalone).
 * `.Pod` yields the pod ID, so it is mapped to a name here.
 */
export async function containerPodName(name: string): Promise<string> {
  const r = await run(PODMAN, ["inspect", "--format", "{{.Pod}}", name]);
  const podId = r.ok ? r.stdout.trim() : "";
  if (!podId) return "";
  const n = await run(PODMAN, ["pod", "inspect", "--format", "{{.Name}}", podId]);
  return n.ok ? n.stdout.trim() : "";
}

/**
 * Networks of a pod, read from its infra container (all containers of a pod
 * share the netns, and network membership is registered under the infra
 * container). Returns null if no such pod exists.
 */
export async function podNetworks(pod: string): Promise<string[] | null> {
  const r = await run(PODMAN, ["pod", "inspect", "--format", "{{.InfraContainerID}}", pod]);
  if (!r.ok) return null;
  const infraId = r.stdout.trim();
  if (!infraId) return null;
  // network membership scan matches by name, so resolve the infra name too
  const nameR = await run(PODMAN, ["inspect", "--format", "{{.Name}}", infraId]);
  const infraName = nameR.ok ? nameR.stdout.trim() : infraId;
  return inspectNetworks(infraName);
}

export async function caddyNetworks(): Promise<string[]> {
  const r = await run(
    PODMAN,
    [
      "inspect",
      "--format",
      "{{range $k, $_ := .NetworkSettings.Networks}}{{$k}} {{end}}",
      CADDY_CONTAINER,
    ],
  );
  if (!r.ok) return [];
  return r.stdout.trim().split(/\s+/).filter(Boolean);
}

export async function connectCaddyToNetwork(network: string): Promise<void> {
  const r = await run(PODMAN, ["network", "connect", network, CADDY_CONTAINER], {
    timeoutMs: 30_000,
  });
  if (!r.ok) {
    throw new Error(
      `podman network connect ${network} ${CADDY_CONTAINER} failed: ${r.stderr.trim()}`,
    );
  }
}

/**
 * Address usable as an upstream host for ports published on the host loopback,
 * as seen from inside the caddy container. Prefers the podman-provided
 * host.containers.internal name; falls back to the first caddy network's gateway.
 */
export async function hostGateway(): Promise<string> {
  const probe = await run(PODMAN, ["exec", CADDY_CONTAINER, "getent", "hosts", "host.containers.internal"]);
  if (probe.ok && probe.stdout.trim()) {
    return "host.containers.internal";
  }
  const nets = await caddyNetworks();
  for (const net of nets) {
    const r = await run(
      PODMAN,
      ["network", "inspect", "--format", "{{(index .Subnets 0).Gateway}}", net],
    );
    if (r.ok && r.stdout.trim()) {
      return r.stdout.trim();
    }
  }
  throw new Error("could not determine a host gateway reachable from the caddy container");
}
