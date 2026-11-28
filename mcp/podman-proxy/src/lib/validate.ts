/**
 * Input validation shared by all tools.
 * The root-owned hosts helper re-validates authoritatively; this layer exists
 * so callers get precise, early errors and so generated files stay filename-safe.
 */
import { HOSTNAME_SUFFIX } from "./config";

const LABEL_RE = /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/;
const IPV4_RE =
  /^(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$/;
const IPV6_RE = /^[0-9a-f:]{2,45}$/i;

export class ValidationError extends Error {}

/**
 * "searxng" -> "searxng.home.arpa"; "searxng.home.arpa." -> "searxng.home.arpa".
 * A dotted name not under the managed suffix is rejected (avoids hijacking
 * unrelated names via the proxy/hosts file).
 */
export function normalizeHostname(input: string): string {
  const raw = input.trim().toLowerCase();
  if (!raw || /\s/.test(raw)) {
    throw new ValidationError(`invalid hostname: ${JSON.stringify(input)}`);
  }
  let name: string;
  if (raw.endsWith(HOSTNAME_SUFFIX)) {
    name = raw.replace(/\.$/, "");
  } else if (raw.includes(".")) {
    throw new ValidationError(
      `hostname must be a single label (suffix ${HOSTNAME_SUFFIX} is appended) or a full name under ${HOSTNAME_SUFFIX}; got "${input}"`,
    );
  } else {
    name = raw + HOSTNAME_SUFFIX;
  }
  for (const label of name.split(".")) {
    if (!LABEL_RE.test(label)) {
      throw new ValidationError(`invalid hostname label "${label}" in "${name}"`);
    }
  }
  if (name.length > 253) {
    throw new ValidationError(`hostname too long: ${name}`);
  }
  return name;
}

/** IPv4 strictly, IPv6 loosely (the helper re-validates with `ipaddress`). */
export function validateIp(ip: string): string {
  const trimmed = ip.trim();
  if (!IPV4_RE.test(trimmed) && !IPV6_RE.test(trimmed)) {
    throw new ValidationError(`invalid IP address: ${ip}`);
  }
  return trimmed;
}

export type Target =
  | { kind: "container"; name: string; containerPort?: number }
  | { kind: "hostport"; host: string; port: number };

/**
 * "searxng" | "searxng:8080" | "127.0.0.1:8888" | "host.containers.internal:8888"
 * Single label + port = container + containerPort. Dotted host + port = host:port.
 */
export function parseTarget(target: string): Target {
  const trimmed = target.trim();
  if (!trimmed) {
    throw new ValidationError("target must not be empty");
  }
  const colon = trimmed.lastIndexOf(":");
  if (colon === -1) {
    if (LABEL_RE.test(trimmed)) {
      return { kind: "container", name: trimmed };
    }
    throw new ValidationError(
      `target "${target}" must be "<container>[:<containerPort>]" or "<host>:<port>"`,
    );
  }
  const hostPart = trimmed.slice(0, colon);
  const portPart = trimmed.slice(colon + 1);
  const port = Number(portPart);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new ValidationError(`invalid port in target "${target}"`);
  }
  if (hostPart === "") {
    throw new ValidationError(`missing host in target "${target}"`);
  }
  if (hostPart.includes(":")) {
    throw new ValidationError(
      `bare IPv6 targets are not supported (use a hostname or a published port): "${target}"`,
    );
  }
  if (hostPart.includes(".") || hostPart === "localhost") {
    const host = hostPart === "localhost" ? "127.0.0.1" : hostPart;
    return { kind: "hostport", host, port };
  }
  if (!LABEL_RE.test(hostPart)) {
    throw new ValidationError(`invalid container name in target "${target}"`);
  }
  return { kind: "container", name: hostPart, containerPort: port };
}
