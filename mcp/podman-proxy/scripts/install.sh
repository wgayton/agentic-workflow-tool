#!/usr/bin/env bash
# podman-proxy MCP install (issue #45).
#
# Phase 1 (default, no root): caddy config layout, quadlet service up, smoke test.
# Phase 2 (--sudo): root-owned hosts helper + sudoers drop-in. Prompts once.
# Phase 3 (--uninstall): remove the privileged parts; sites/entries persist.
#
# Reuses the existing ~/.config/containers/systemd/caddy.container quadlet
# (caddy:alpine, ports 80/443) and the Caddyfile at ~/containers/caddy.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
HELPER_SRC="$SCRIPT_DIR/hosts-helper.py"
CADDY_DIR="${SCI_PROXY_CADDY_DIR:-$HOME/containers/caddy}"
CADDY_UNIT="$HOME/.config/containers/systemd/caddy.container"
CADDY_SERVICE="caddy.service"
IMAGE="docker.io/library/caddy:alpine"
HELPER_DIR="/usr/local/lib/sci-proxy"

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m==>\033[0m %s\n' "$*" >&2; }

phase_checks() {
  command -v podman >/dev/null 2>&1 || { warn "podman not found on PATH"; exit 1; }
  command -v bun >/dev/null 2>&1 || warn "bun not found on PATH — needed to run the MCP server (https://bun.sh)"
  if ! systemctl --user is-system-running >/dev/null 2>&1; then
    warn "systemd user session not running; service management may fail"
  fi
  [ -f "$CADDY_UNIT" ] || warn "no caddy quadlet unit at $CADDY_UNIT (expected the pre-existing one)"
}

phase_config() {
  mkdir -p "$CADDY_DIR/sites"
  chmod 755 "$CADDY_DIR" "$CADDY_DIR/sites"
  # The caddy container must see sites/ for "import sites/*.caddy" to resolve.
  if [ -f "$CADDY_UNIT" ] && ! grep -q 'containers/caddy/sites' "$CADDY_UNIT"; then
    info "adding sites/ volume to $CADDY_UNIT (backup: caddy.container.pre-mcp)"
    cp -a "$CADDY_UNIT" "$CADDY_UNIT.pre-mcp"
    printf '# MCP-managed per-hostname site files (issue #45); imported by the Caddyfile\nVolume=%%h/containers/caddy/sites:/etc/caddy/sites:Z\n' >> "$CADDY_UNIT"
  fi
  if [ ! -f "$CADDY_DIR/Caddyfile" ]; then
    info "creating default $CADDY_DIR/Caddyfile"
    cat > "$CADDY_DIR/Caddyfile" <<'EOF'
{
    auto_https disable_redirects
}

http://*.home.arpa {
    redir https://{host}{uri}
}

# BEGIN sci-proxy-mcp (added by podman-proxy MCP)
import sites/*.caddy
# END sci-proxy-mcp
EOF
  elif ! grep -q '^import sites/' "$CADDY_DIR/Caddyfile"; then
    info "adding sites/ import to existing Caddyfile (backup: Caddyfile.pre-mcp)"
    cp -a "$CADDY_DIR/Caddyfile" "$CADDY_DIR/Caddyfile.pre-mcp"
    printf '\n# BEGIN sci-proxy-mcp (added by podman-proxy MCP)\nimport sites/*.caddy\n# END sci-proxy-mcp\n' >> "$CADDY_DIR/Caddyfile"
  fi
  if ! ls "$CADDY_DIR"/sites/*.caddy >/dev/null 2>&1; then
    # caddy import needs at least one match; a comments-only file satisfies it.
    printf '# placeholder so "import sites/*.caddy" always matches (managed by podman-proxy MCP)\n' > "$CADDY_DIR/sites/000-placeholder.caddy"
  fi
}

phase_caddy() {
  podman image exists "$IMAGE" || podman pull "$IMAGE"
  systemctl --user daemon-reload
  # Quadlet units are generator-generated: daemon-reload handles enablement
  # (the .container [Install] section wires it to default.target); just start.
  systemctl --user start "$CADDY_SERVICE"
  for _ in $(seq 1 30); do
    if podman exec caddy caddy version >/dev/null 2>&1; then
      info "caddy is up: $(podman exec caddy caddy version)"
      return 0
    fi
    sleep 1
  done
  warn "caddy did not become ready within 30s — check: journalctl --user -u $CADDY_SERVICE"
  return 1
}

phase_sudo() {
  [ -f "$HELPER_SRC" ] || { warn "helper source missing: $HELPER_SRC"; exit 1; }
  info "installing root-owned hosts helper + sudoers rule (password prompt expected)"
  sudo install -D -o root -g root -m 0755 "$HELPER_SRC" "$HELPER_DIR/hosts-helper"

  local tmp_suffixes
  tmp_suffixes="$(mktemp)"
  printf '# one allowed DNS suffix per line for sci-proxy-managed hosts entries\nhome.arpa\n' > "$tmp_suffixes"
  sudo install -D -o root -g root -m 0644 "$tmp_suffixes" "$HELPER_DIR/allowed-suffixes"
  rm -f "$tmp_suffixes"

  printf '%s ALL=(root) NOPASSWD: %s/hosts-helper\n' "$(id -un)" "$HELPER_DIR" \
    | sudo tee /etc/sudoers.d/sci-proxy-hosts >/dev/null
  sudo chmod 0440 /etc/sudoers.d/sci-proxy-hosts
  sudo visudo -cf /etc/sudoers.d/sci-proxy-hosts

  info "running helper selftest"
  "$HELPER_DIR/hosts-helper" selftest
  info "verifying sudo path"
  if sudo -n "$HELPER_DIR/hosts-helper" list >/dev/null 2>&1; then
    info "hosts helper ready (passwordless sudo verified)"
  else
    warn "sudo path verification failed; re-run with --sudo after fixing the error above"
    exit 1
  fi
}

phase_uninstall() {
  info "removing sudoers rule + helper (sites/ files and hosts entries persist)"
  sudo rm -f /etc/sudoers.d/sci-proxy-hosts "$HELPER_DIR/hosts-helper" "$HELPER_DIR/allowed-suffixes"
  sudo visudo -c
  info "caddy service left running (shared infrastructure); to stop it:"
  echo "  systemctl --user disable --now $CADDY_SERVICE && podman rm -f caddy"
  info "remove managed sites/entries via the MCP tools or manually from $CADDY_DIR/sites and /etc/hosts"
}

usage() {
  sed -n '2,12p' "${BASH_SOURCE[0]}"
}

case "${1:-}" in
  "")
    phase_checks
    phase_config
    phase_caddy || true
    info "phase 2 (one-time, needs your password): bash mcp/podman-proxy/scripts/install.sh --sudo"
    info "then restart opencode so the podman-proxy MCP server connects"
    ;;
  --sudo)
    phase_checks
    phase_sudo
    ;;
  --uninstall)
    phase_uninstall
    ;;
  -h|--help|help)
    usage
    ;;
  *)
    warn "unknown option: $1"
    usage
    exit 2
    ;;
esac
