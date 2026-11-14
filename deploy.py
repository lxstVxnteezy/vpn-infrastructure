"""Operator console for VPN backups and restores. Requires Python and OpenSSH."""

import argparse
import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import zlib

from remote import ROLES, load_archive

ROOT = Path(__file__).resolve().parent
PRIVATE = ROOT / ".private"


def load_inventory():
    custom = ROOT / "inventory.json"
    return json.loads((custom if custom.exists() else ROOT / "inventory.example.json").read_text(encoding="utf-8"))


def ssh_args(node):
    if not re.fullmatch(r"[a-zA-Z0-9.:-]+", node["host"]) or node["host"].startswith("-"):
        raise ValueError("Invalid SSH hostname")
    return [
        "ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", "ConnectTimeout=10", "-p", str(int(node["ssh_port"])), "root@" + node["host"],
    ]


def python_command(code, *args):
    """Build a remote ``python3 -c`` command that carries ``code`` as compressed base64.

    Git for Windows' MSYS ssh.exe mangles long arguments full of quotes, which breaks a
    shell-quoted script. Base64 has no quotes or spaces, so any ssh client passes it intact.
    """
    blob = base64.b64encode(zlib.compress(code.encode("utf-8"), 9)).decode("ascii")
    loader = "import base64,sys,zlib;exec(zlib.decompress(base64.b64decode(sys.argv.pop(1))))"
    return shlex.join(["python3", "-c", loader, blob, *args])


def remote(node, role, action, *, source=None, output=None, email="", de_host=""):
    # The program arrives as a shell argument. Stdin remains available for a binary archive.
    script = (ROOT / "remote.py").read_text(encoding="utf-8")
    command = python_command(script, action, role, node["domain"], email, de_host)
    return subprocess.run(
        ssh_args(node) + [command], stdin=source, stdout=output, check=True
    )


def backup(inventory):
    PRIVATE.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for role in ("de", "ru"):
        destination = PRIVATE / f"{role}-{stamp}.tar.gz"
        partial = destination.with_suffix(".gz.part")
        try:
            with partial.open("xb") as output:
                remote(inventory[role], role, "backup", output=output)
            load_archive(partial, role, inventory[role]["domain"])
            partial.replace(destination)
        finally:
            partial.unlink(missing_ok=True)
        print(f"Backup verified: {destination}")


def restore(inventory, role, archive, fresh):
    node = inventory[role]
    load_archive(archive, role, node["domain"])
    with archive.open("rb") as source:
        remote(node, role, "fresh" if fresh else "restore", source=source,
               email=inventory.get("acme_email", ""), de_host=inventory["de"]["host"])


def menu(inventory):
    print("1  Status (RU and DE)\n2  Backup (DE then RU)\n3  Restore from backup\n4  Install NEW cascade (wizard)")
    choice = input("> ").strip()
    if choice == "4":
        from bootstrap import install, wizard
        install(wizard(), apply=True)
        return
    if choice == "1":
        for role in ("de", "ru"):
            remote(inventory[role], role, "status")
    elif choice == "2":
        backup(inventory)
    elif choice == "3":
        role = input("Role [de/ru]: ").strip()
        node = inventory[role]
        backups = sorted(PRIVATE.glob(f"{role}-*.tar.gz"), reverse=True)
        default = str(backups[0]) if backups else ""
        archive = Path(input(f"Archive [{default}]: ").strip().strip('"') or default)
        fresh = input("Fresh Ubuntu VPS with the same domain? [y/N]: ").lower() == "y"
        print(f"Restore {role} on {node['host']}:{node['ssh_port']} using {archive}")
        if input(f"Type {role} to apply: ").strip() == role:
            restore(inventory, role, archive, fresh)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action")
    commands.add_parser("status")
    commands.add_parser("backup")
    command = commands.add_parser("restore")
    command.add_argument("role", choices=ROLES)
    command.add_argument("archive", type=Path)
    command.add_argument("--fresh", action="store_true")
    command.add_argument("--apply", action="store_true", required=True)
    args = parser.parse_args()
    inventory = load_inventory()
    if args.action == "backup":
        backup(inventory)
    elif args.action == "status":
        for role in ("de", "ru"):
            remote(inventory[role], role, "status")
    elif args.action == "restore":
        restore(inventory, args.role, args.archive, args.fresh)
    else:
        menu(inventory)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(f"SSH operation failed (exit code {error.returncode})")
    except (OSError, ValueError, KeyError) as error:
        sys.exit(str(error))
