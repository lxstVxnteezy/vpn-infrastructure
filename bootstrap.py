"""Install a new two-node cascade using Python 3.10+ and OpenSSH."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import socket
import subprocess
import sys

from deploy import ROOT, PRIVATE, ssh_args


def validate(config):
    if not re.fullmatch(r"[A-Za-z0-9_.+%-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", config["acme_email"]):
        raise ValueError("Enter a valid ACME email")
    for role in ("ru", "de"):
        node = config[role]
        ipaddress.IPv4Address(node["host"])
        if not 1 <= int(node["ssh_port"]) <= 65535:
            raise ValueError("Invalid SSH port")
        if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", node["domain"]):
            raise ValueError("Use a lowercase public DNS name, without https://")
    if config["ru"]["host"] == config["de"]["host"] or config["ru"]["domain"] == config["de"]["domain"]:
        raise ValueError("RU and DE must have different IPs and domains")
    return config


def private_json(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        json.dump(data, output, indent=2)
    temporary.replace(path)


def wizard():
    path = ROOT / "install.json"
    if path.exists():
        return path
    print("New Ubuntu 24.04 x86_64 VPSs; DNS and SSH keys must already be ready.")
    config = {"acme_email": input("Email for Let's Encrypt: ").strip()}
    for role in ("de", "ru"):
        config[role] = {"host": input(f"{role.upper()} IPv4: ").strip(),
                        "ssh_port": int(input("SSH port [22]: ").strip() or "22"),
                        "domain": input("DNS domain: ").strip().lower()}
    private_json(path, validate(config))
    return path


def invoke(config, state, role, action, relay=None):
    # Secrets travel through encrypted stdin, never through the SSH command line.
    helper = (ROOT / "remote.py").read_text(encoding="utf-8")
    installer = (ROOT / "bootstrap_remote.py").read_text(encoding="utf-8")
    code = ("import types,sys,json,io\ne=json.load(sys.stdin)\n"
            "m=types.ModuleType('remote')\nsys.modules['remote']=m\n"
            "exec(e['helper'],m.__dict__)\n"
            "sys.stdin=io.StringIO(json.dumps(e['payload']))\n"
            "exec(e['installer'])\n")
    payload = {"config": config, "id": state["id"], "credentials": state[role],
               "role": role, "action": action, "relay": relay}
    result = subprocess.run(ssh_args(config[role]) + [shlex.join(["python3", "-c", code])],
                            input=json.dumps({"helper": helper, "installer": installer, "payload": payload}),
                            text=True, stdout=subprocess.PIPE)
    if result.returncode:
        raise ValueError(f"{role}: {action} failed. Fix the reported cause and rerun the same command.")
    return json.loads(result.stdout)


def install(path, apply=False):
    config = validate(json.loads(path.read_text(encoding="utf-8-sig")))
    for role in ("de", "ru"):
        node = config[role]
        records = socket.getaddrinfo(node["domain"], None, type=socket.SOCK_STREAM)
        addresses = {row[4][0] for row in records}
        if addresses != {node["host"]}:
            raise ValueError(f"{role}: DNS must resolve only to {node['host']}; found {sorted(addresses)}. Remove stale AAAA records / DNS proxy.")
    state_path = PRIVATE / "install-state.json"
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state["config"] != config:
            raise ValueError("Saved deployment belongs to different settings; keep its state and use a separate checkout for a new deployment")
    else:
        state = {"id": secrets.token_hex(16), "config": config}
        for role in ("de", "ru"):
            state[role] = {"username": "vpnadmin", "password": secrets.token_urlsafe(24),
                           "path": "/" + secrets.token_hex(12) + "/"}
        if apply:
            private_json(state_path, state)
    for role in ("de", "ru"):
        print(f"Checking {role.upper()} {config[role]['host']}...", flush=True)
        invoke(config, state, role, "check")
    if not apply:
        print("Preflight passed. Installation: python bootstrap.py --config " + str(path) + " --apply")
        return
    results = {}
    for role in ("de", "ru"):
        print(f"Installing {role.upper()} (downloads and ACME may take several minutes)...", flush=True)
        results[role] = invoke(config, state, role, "install", results.get("de"))
        state["results"] = results
        private_json(state_path, state)
    destination = PRIVATE / "connection.txt"
    lines = ["Import into Happ:", results["ru"]["link"], "", "HTTPS subscription:", results["ru"]["subscription"], ""]
    for role in ("ru", "de"):
        node, credentials = config[role], state[role]
        port = 58291 if role == "ru" else 58292
        lines += [role.upper() + " panel (keep this SSH tunnel open):",
                  f"ssh -N -p {node['ssh_port']} -L {port}:127.0.0.1:{port} root@{node['host']}",
                  f"http://127.0.0.1:{port}{credentials['path']}",
                  "Login: " + credentials["username"], "Password: " + credentials["password"], ""]
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        output.write("\n".join(lines))
    print(f"Installed. Credentials and Happ links: {destination}\nCheck the external IP in Happ: it must be the DE IP.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--apply", action="store_true", help="Install after preflight; otherwise only check")
    args = parser.parse_args()
    install(args.config or wizard(), args.apply)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
