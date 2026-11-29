#!/usr/bin/env python3
"""Root-owned helper managing the sci-proxy-mcp block in /etc/hosts.

Installed by `install.sh --sudo` to /usr/local/lib/sci-proxy/hosts-helper
(root:root 0755) and permitted via /etc/sudoers.d/sci-proxy-hosts for the lab
user only. Deliberately honors no environment variables: the install path,
hosts path and suffix allowlist are fixed constants so a caller cannot make
root write elsewhere.

Managed entries live exclusively inside:
    # BEGIN sci-proxy-mcp
    ...
    # END sci-proxy-mcp

Usage:
    hosts-helper list
    hosts-helper add <ip> <hostname>
    hosts-helper remove <hostname>
    hosts-helper selftest     # runs against a temp copy, never /etc/hosts
"""
from __future__ import annotations

import fcntl
import ipaddress
import os
import re
import sys
import tempfile

BEGIN = "# BEGIN sci-proxy-mcp"
END = "# END sci-proxy-mcp"
HOSTS = "/etc/hosts"
BACKUP = "/etc/hosts.sci-proxy-mcp.bak"
SUFFIX_FILE = "/usr/local/lib/sci-proxy/allowed-suffixes"

LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


class HelperError(RuntimeError):
    """Refusable input or state; message is shown to the caller."""


def allowed_suffixes(path: str = SUFFIX_FILE) -> list[str]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = [ln.strip().lower().lstrip(".") for ln in fh]
    except OSError as exc:
        raise HelperError(f"cannot read suffix allowlist {path}: {exc}") from exc
    suffixes = [ln for ln in lines if ln and not ln.startswith("#")]
    if not suffixes:
        raise HelperError(f"no allowed suffixes configured in {path}")
    return suffixes


def validate_hostname(name: str, suffixes: list[str]) -> str:
    name = name.strip().lower().rstrip(".")
    if not name or re.search(r"\s", name):
        raise HelperError(f"invalid hostname: {name!r}")
    if not any(name.endswith("." + s) for s in suffixes):
        raise HelperError(f"hostname {name!r} is not under an allowed suffix {suffixes}")
    for label in name.split("."):
        if not LABEL_RE.match(label):
            raise HelperError(f"invalid label {label!r} in hostname {name!r}")
    if len(name) > 253:
        raise HelperError(f"hostname too long: {name!r}")
    return name


def validate_ip(ip: str) -> str:
    try:
        return str(ipaddress.ip_address(ip.strip()))
    except ValueError as exc:
        raise HelperError(f"invalid IP address: {ip!r}") from exc


def block_bounds(lines: list[str]) -> tuple[int, int]:
    """Return (begin_index, end_index) of the managed block."""
    try:
        b = next(i for i, ln in enumerate(lines) if ln.strip() == BEGIN)
        e = next(i for i, ln in enumerate(lines) if ln.strip() == END)
    except StopIteration:
        raise HelperError(f"no {BEGIN!r} / {END!r} block found") from None
    if e < b:
        raise HelperError("managed marker block is inverted; fix the file manually")
    return b, e


def find_existing_hostname(data: str, hostname: str) -> int | None:
    """1-based line number where hostname appears as an address token, anywhere."""
    for idx, line in enumerate(data.splitlines(), start=1):
        tokens = line.split("#", 1)[0].split()
        if len(tokens) >= 2 and hostname in tokens[1:]:
            return idx
    return None


def render(data: str, action: str, ip: str, hostname: str) -> str:
    lines = data.splitlines()
    if action == "add":
        entry = f"{ip}\t{hostname}"
        try:
            b, e = block_bounds(lines)
        except HelperError:
            if lines and lines[-1].strip() != "":
                lines.append("")
            lines.extend([BEGIN, entry, END])
        else:
            block = lines[b + 1 : e]
            if any(hostname in ln.split() for ln in block):
                raise HelperError(f"hostname {hostname!r} already in managed block")
            block.append(entry)
            lines[b + 1 : e] = block
    elif action == "remove":
        try:
            b, e = block_bounds(lines)
        except HelperError:
            raise HelperError(
                f"hostname {hostname!r} not found: no managed block exists yet in the hosts file"
            ) from None
        before = lines[b + 1 : e]
        after = [ln for ln in before if hostname not in ln.split()]
        if len(after) == len(before):
            raise HelperError(f"hostname {hostname!r} not found in managed block")
        lines[b + 1 : e] = after
    else:
        raise HelperError(f"unknown action {action!r}")
    out = "\n".join(lines)
    return out if out.endswith("\n") else out + "\n"


def mutate(hosts_path: str, action: str, ip: str, hostname: str) -> None:
    """Locked, atomic, ownership-preserving edit of hosts_path."""
    st = os.stat(hosts_path)
    lock_fd = os.open(hosts_path, os.O_RDONLY)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        with open(hosts_path, "r", encoding="utf-8") as fh:
            current = fh.read()
        existing = find_existing_hostname(current, hostname)
        if action == "add" and existing is not None:
            raise HelperError(
                f"hostname {hostname!r} already present in {hosts_path} on line {existing}"
            )
        new_data = render(current, action, ip, hostname)
        backup = BACKUP if hosts_path == HOSTS else hosts_path + ".bak"
        try:
            with open(backup, "w", encoding="utf-8") as bk:
                bk.write(current)
        except OSError:
            pass  # backup is best-effort
        fd, tmp_path = tempfile.mkstemp(prefix=".hosts-", dir=os.path.dirname(hosts_path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp:
                tmp.write(new_data)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.chmod(tmp_path, st.st_mode & 0o777)
            os.chown(tmp_path, st.st_uid, st.st_gid)
            os.replace(tmp_path, hosts_path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def list_entries(hosts_path: str = HOSTS) -> list[str]:
    """Entries inside the managed block; no block yet -> empty (not an error)."""
    with open(hosts_path, "r", encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    try:
        b, e = block_bounds(lines)
    except HelperError:
        return []
    return [ln for ln in lines[b + 1 : e] if ln.strip()]


def cmd_list() -> int:
    for ln in list_entries():
        print(ln)
    return 0


def selftest() -> int:
    """Exercise add/remove/list/validation against a temp copy; never /etc/hosts."""
    failures = 0

    def check(name: str, fn, expect_error: bool = False) -> None:
        nonlocal failures
        try:
            fn()
            if expect_error:
                print(f"FAIL {name}: expected HelperError")
                failures += 1
            else:
                print(f"PASS {name}")
        except HelperError as exc:
            if expect_error:
                print(f"PASS {name} (rejected: {exc})")
            else:
                print(f"FAIL {name}: unexpected HelperError: {exc}")
                failures += 1

    with tempfile.TemporaryDirectory() as td:
        hosts_path = os.path.join(td, "hosts")
        base = "127.0.0.1 localhost\n::1 localhost\n192.168.1.10 hand.edited.example\n"
        with open(hosts_path, "w", encoding="utf-8") as fh:
            fh.write(base)
        suffix_path = os.path.join(td, "allowed-suffixes")
        with open(suffix_path, "w", encoding="utf-8") as fh:
            fh.write("# test allowlist\nhome.arpa\n")
        suffixes = allowed_suffixes(suffix_path)
        good = "searxng.home.arpa"

        check("validate ok", lambda: validate_hostname(good, suffixes))
        check("validate wrong suffix", lambda: validate_hostname("foo.example.com", suffixes), expect_error=True)
        check("validate bad label", lambda: validate_hostname("-bad.home.arpa", suffixes), expect_error=True)
        check("validate bad ip", lambda: validate_ip("999.1.1.1"), expect_error=True)
        check(
            "add",
            lambda: mutate(hosts_path, "add", "127.0.0.1", validate_hostname(good, suffixes)),
        )
        check(
            "add duplicate (block)",
            lambda: mutate(hosts_path, "add", "127.0.0.1", validate_hostname(good, suffixes)),
            expect_error=True,
        )
        check(
            "add hostname already outside block",
            lambda: mutate(hosts_path, "add", "127.0.0.1", "hand.edited.example"),
            expect_error=True,
        )
        check(
            "remove",
            lambda: mutate(hosts_path, "remove", "", good),
        )
        check("remove missing", lambda: mutate(hosts_path, "remove", "", good), expect_error=True)

        no_block = os.path.join(td, "hosts-noblock")
        with open(no_block, "w", encoding="utf-8") as fh:
            fh.write(base)
        if list_entries(no_block) == []:
            print("PASS list without block returns empty (not an error)")
        else:
            print("FAIL list without block returns empty")
            failures += 1
        if list_entries(hosts_path) == []:
            print("PASS list after remove is empty")
        else:
            print("FAIL list after remove is empty")
            failures += 1

        with open(hosts_path, "r", encoding="utf-8") as fh:
            final = fh.read()
        if BEGIN in final and END in final and good not in final and "hand.edited.example" in final:
            print("PASS unrelated lines + markers preserved")
        else:
            print("FAIL unrelated lines + markers preserved")
            failures += 1
        print(f"selftest: {'PASS' if failures == 0 else f'{failures} FAILURE(S)'}")
    return 0 if failures == 0 else 1


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 1 and argv[0] == "selftest":
            return selftest()
        if len(argv) == 1 and argv[0] == "list":
            return cmd_list()
        if len(argv) == 3 and argv[0] == "add":
            ip = validate_ip(argv[1])
            hostname = validate_hostname(argv[2], allowed_suffixes())
            mutate(HOSTS, "add", ip, hostname)
            print(f"OK add {ip} {hostname}")
            return 0
        if len(argv) == 2 and argv[0] == "remove":
            hostname = validate_hostname(argv[1], allowed_suffixes())
            mutate(HOSTS, "remove", "", hostname)
            print(f"OK remove {hostname}")
            return 0
    except HelperError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
