"""Remote fresh-install worker. JSON stdin/stdout; progress goes to stderr."""

import base64
import hashlib
import http.cookiejar
import ipaddress
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
import uuid

from remote import (DB, PANEL, UNIT, CADDYFILE, certificate_ready, fresh_certificates,
                    install_de_reload, listeners, wait_for)

VERSION = "v3.11.0"
ARCHIVE_SHA256 = "0ddfa4702f595442e2962acd81addc768fdacaa4ff2672c971a0463dae744916"
MARKER = Path("/etc/vpn-bootstrap/state.json")


def run(*args, **kwargs):
    return subprocess.run(args, check=True, stdout=sys.stderr, **kwargs)


def save(state):
    MARKER.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = MARKER.with_suffix(".tmp")
    temporary.write_text(json.dumps(state), encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(MARKER)


def check(payload):
    role, config = payload["role"], payload["config"]
    if os.geteuid() != 0 or os.uname().machine != "x86_64":
        raise ValueError("Requires root on x86_64")
    os_release = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
    if os_release.get("ID", "").strip('"') != "ubuntu" or os_release.get("VERSION_ID", "").strip('"') != "24.04":
        raise ValueError("Supported OS: Ubuntu 24.04")
    if not Path("/run/systemd/system").is_dir():
        raise ValueError("Requires running systemd")
    for node in config.values():
        if isinstance(node, dict) and "domain" in node:
            addresses = {row[4][0] for row in socket.getaddrinfo(node["domain"], None, type=socket.SOCK_STREAM)}
            if addresses != {node["host"]}:
                raise ValueError("DNS does not match the inventory on this VPS")
    if MARKER.exists():
        state = json.loads(MARKER.read_text())
        if state["id"] != payload["id"] or state["config"] != config or state["role"] != role:
            raise ValueError("VPS belongs to a different deployment; refusing overwrite")
        return state
    if any(path.exists() for path in (DB, PANEL, UNIT, CADDYFILE, Path("/etc/default/x-ui"))):
        raise ValueError("Existing 3x-ui/Caddy configuration found. Use fresh VPSs or the recovery commands")
    occupied = listeners()
    ports = (80, 443, 58443, 58292, 58446) if role == "de" else (80, 56080, 58291, 58446)
    if occupied & {("tcp", str(port)) for port in ports}:
        raise ValueError("Required TCP ports are already occupied")
    # Do not rewrite an operator's host firewall. Require provider firewall or a clean host.
    if shutil.which("ufw"):
        result = subprocess.run(["ufw", "status"], capture_output=True, text=True, check=True)
        if "Status: active" in result.stdout:
            raise ValueError("Active UFW detected. Prepare a clean VPS and provider firewall as documented")
    return {"id": payload["id"], "config": config, "role": role, "stage": "new"}


def download_panel():
    url = f"https://github.com/MHSanaei/3x-ui/releases/download/{VERSION}/x-ui-linux-amd64.tar.gz"
    with tempfile.TemporaryDirectory(prefix="vpn-release-") as directory:
        archive = Path(directory) / "release.tar.gz"
        run("curl", "-fL", "--retry", "3", "--connect-timeout", "20", "--max-time", "600", "-o", str(archive), url)
        digest = hashlib.sha256()
        with archive.open("rb") as source:
            while block := source.read(1024 * 1024):
                digest.update(block)
        if digest.hexdigest() != ARCHIVE_SHA256:
            raise ValueError("3x-ui archive SHA256 mismatch; installation stopped")
        stage = Path(directory) / "unpacked"
        stage.mkdir()
        with tarfile.open(archive) as tar:
            for member in tar.getmembers():
                parts = Path(member.name).parts
                if not parts or parts[0] != "x-ui" or ".." in parts or member.name.startswith("/") or not (member.isfile() or member.isdir()):
                    raise ValueError("Unexpected release archive entry")
            tar.extractall(stage, filter="data")
        source = stage / "x-ui"
        for relative in ("x-ui", "bin/xray-linux-amd64", "x-ui.service.debian"):
            if not (source / relative).is_file():
                raise ValueError("Release is missing a required file")
        PANEL.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, PANEL, dirs_exist_ok=True)
        for relative in ("x-ui", "bin/xray-linux-amd64"):
            (PANEL / relative).chmod(0o755)
        shutil.copyfile(PANEL / "x-ui.service.debian", UNIT)
        UNIT.chmod(0o644)


def setting_values(values):
    with sqlite3.connect(DB) as db:
        for key, value in values.items():
            db.execute("DELETE FROM settings WHERE key=?", (key,))
            db.execute("INSERT INTO settings(key,value) VALUES(?,?)", (key, str(value)))


class PanelAPI:
    def __init__(self, port, credentials):
        self.base = f"http://127.0.0.1:{port}" + credentials["path"]
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.token = ""
        self.token = self.call("csrf-token")
        self.call("login", {"username": credentials["username"], "password": credentials["password"]})
        self.token = self.call("csrf-token")

    def call(self, path, data=None):
        body = None if data is None else urllib.parse.urlencode(data).encode()
        request = urllib.request.Request(self.base + path, data=body, headers={"X-CSRF-Token": self.token})
        with self.opener.open(request, timeout=30) as response:
            result = json.load(response)
        if not result.get("success"):
            # API messages can contain submitted configuration. Keep secrets out of logs.
            raise ValueError("3x-ui API rejected " + path)
        return result.get("obj")


def stream(private_key, public_key, short_id, domain):
    return {"network": "xhttp", "security": "reality", "xhttpSettings": {"path": "/xhttp", "mode": "auto"},
            "realitySettings": {"show": False, "target": domain + ":443", "xver": 0,
                                "serverNames": [domain], "privateKey": private_key, "shortIds": [short_id],
                                "settings": {"publicKey": public_key, "fingerprint": "chrome", "spiderX": "/"}}}


def relay_outbound(relay, config):
    return {"tag": "to-de-xhttp", "protocol": "vless",
            "settings": {"vnext": [{"address": config["de"]["host"], "port": 58443,
                                      "users": [{"id": relay["uuid"], "encryption": "none", "flow": ""}]}]},
            "streamSettings": {"network": "xhttp", "security": "reality",
                               "xhttpSettings": {"path": "/xhttp", "mode": "auto"},
                               "realitySettings": {"serverName": config["de"]["domain"], "fingerprint": "chrome",
                                                   "publicKey": relay["public_key"], "shortId": relay["short_id"], "spiderX": "/"}}}


def configure_api(api, payload, state):
    role, config = payload["role"], payload["config"]
    port = 56080 if role == "ru" else 58443
    inbound = {"enable": "true", "remark": "RU-DE cascade" if role == "ru" else "RU relay",
               "listen": "0.0.0.0", "port": port, "protocol": "vless",
               "tag": f"in-{port}-xhttp", "expiryTime": 0, "total": 0,
               "shareAddrStrategy": "custom", "shareAddr": config[role]["domain"],
               "settings": json.dumps({"decryption": "none", "clients": [
                   {"id": state["uuid"], "email": "phone" if role == "ru" else "ru-relay", "flow": "",
                    "enable": True, "subId": state["sub_id"], "totalGB": 0, "expiryTime": 0, "limitIp": 0}]}),
               "streamSettings": json.dumps(stream(state["private_key"], state["public_key"], state["short_id"], config["de"]["domain"])),
               "sniffing": json.dumps({"enabled": False, "destOverride": ["http", "tls"]})}
    existing = api.call("panel/api/inbounds/list")
    matching = [item for item in existing if item["port"] == port]
    if matching:
        # An interrupted run may have committed the API request before saving its checkpoint.
        settings = matching[0]["settings"]
        if isinstance(settings, str):
            settings = json.loads(settings)
        clients = settings["clients"]
        if len(clients) != 1 or clients[0]["id"] != state["uuid"]:
            raise ValueError("Inbound has been modified; refusing to overwrite clients")
        tag = matching[0]["tag"]
    else:
        api.call("panel/api/inbounds/add", inbound)
        tag = next(item["tag"] for item in api.call("panel/api/inbounds/list") if item["port"] == port)
    if role == "ru":
        template = api.call("panel/api/xray/", {})
        if isinstance(template, str):
            template = json.loads(template)
        template = template.get("xraySetting", template)
        if isinstance(template, str):
            template = json.loads(template)
        template["outbounds"] = [item for item in template["outbounds"] if item["tag"] != "to-de-xhttp"]
        template["outbounds"].append(relay_outbound(payload["relay"], config))
        rules = template["routing"]["rules"]
        rules = [rule for rule in rules if tag not in rule.get("inboundTag", [])]
        # Preserve the panel API first; all traffic of this VPN inbound goes to DE.
        index = next((i + 1 for i, rule in enumerate(rules) if rule.get("outboundTag") == "api"), 0)
        rules.insert(index, {"type": "field", "inboundTag": [tag], "outboundTag": "to-de-xhttp"})
        template["routing"]["rules"] = rules
        api.call("panel/api/xray/update", {"xraySetting": json.dumps(template)})


def readiness(role):
    ports = (58291, 56080, 58446) if role == "ru" else (58292, 58443, 58446, 443)
    return {("tcp", str(port)) for port in ports}.issubset(listeners())


def certificates(role, domain, email):
    if role == "ru":
        return fresh_certificates(role, domain, email)
    # This path is owned by this fresh deployment (checked before the first mutation).
    # Always complete apt/configuration after an interrupted package installation.
    run("apt-get", "install", "-y", "caddy", "ca-certificates", "openssl")
    CADDYFILE.write_text("{\n    email " + email + "\n"
                         "    acme_ca https://acme-v02.api.letsencrypt.org/directory\n}\n"
                         + domain + ' {\n    respond "OK" 200\n}\n')
    CADDYFILE.chmod(0o644)
    run("systemctl", "enable", "caddy")
    run("systemctl", "restart", "caddy")
    directory = Path("/var/lib/caddy/.local/share/caddy/certificates/acme-v02.api.letsencrypt.org-directory") / domain
    pair = directory / (domain + ".crt"), directory / (domain + ".key")
    wait_for(lambda: certificate_ready(*pair, domain), 180, "Caddy certificate unavailable; check DNS, ports 80/443 and journalctl -u caddy")
    return pair


def install(payload, state):
    role, config = payload["role"], payload["config"]
    domain, credentials = config[role]["domain"], payload["credentials"]
    port = 58291 if role == "ru" else 58292
    os.environ["DEBIAN_FRONTEND"] = "noninteractive"
    save(state)  # Ownership marker precedes all changes and allows only this deployment to resume.
    if state["stage"] == "new":
        run("apt-get", "update")
        run("apt-get", "install", "-y", "curl", "ca-certificates", "openssl", "tar")
        download_panel()
        # The CLI initializes SQLite and bcrypt credentials without starting a public panel.
        result = subprocess.run([str(PANEL / "x-ui"), "setting", "-username", credentials["username"],
                                 "-password", credentials["password"], "-listenIP", "127.0.0.1",
                                 "-port", str(port), "-webBasePath", credentials["path"]],
                                cwd=PANEL, capture_output=True, text=True)
        if result.returncode or not DB.exists():
            raise ValueError("Panel database initialization failed")
        setting_values({"subEnable": "false"})
        state["stage"] = "panel"
        save(state)
    if state["stage"] == "panel":
        pair = certificates(role, domain, config["acme_email"])
        state["pair"] = list(map(str, pair))
        key_result = subprocess.run([str(PANEL / "bin/xray-linux-amd64"), "x25519"], check=True, capture_output=True, text=True)
        keys = dict(line.split(":", 1) for line in key_result.stdout.splitlines() if ":" in line)
        state["private_key"] = keys.get("PrivateKey", keys.get("Private key", "")).strip()
        state["public_key"] = keys.get("Password (PublicKey)", keys.get("Password", keys.get("PublicKey", keys.get("Public key", "")))).strip()
        if not state["private_key"] or not state["public_key"]:
            raise ValueError("Unrecognized Xray x25519 output")
        state.update(uuid=str(uuid.uuid4()), short_id=secrets.token_hex(8), sub_id=secrets.token_hex(16), stage="certificates")
        save(state)
    if state["stage"] == "certificates":
        run("systemctl", "daemon-reload")
        run("systemctl", "stop", "x-ui")
        setting_values({"webListen": "127.0.0.1", "webPort": port, "webBasePath": credentials["path"],
                        "subEnable": "true", "subListen": "0.0.0.0", "subPort": 58446, "subDomain": domain,
                        "subPath": "/sub/", "subURI": f"https://{domain}:58446/sub/",
                        "subCertFile": state["pair"][0], "subKeyFile": state["pair"][1]})
        run("systemctl", "daemon-reload")
        run("systemctl", "enable", "--now", "x-ui")
        wait_for(lambda: ("tcp", str(port)) in listeners(), 30, "Panel did not start")
        api = PanelAPI(port, credentials)
        configure_api(api, payload, state)
        run("systemctl", "restart", "x-ui")
        if role == "de":
            install_de_reload(tuple(Path(path) for path in state["pair"]))
        state["stage"] = "configured"
        save(state)
    wait_for(lambda: readiness(role), 30, "Required listeners did not start; inspect journalctl -u x-ui")
    run(str(PANEL / "bin/xray-linux-amd64"), "run", "-test", "-config", str(PANEL / "bin/config.json"), cwd=PANEL)
    subscription = f"https://{domain}:58446/sub/{state['sub_id']}"
    # Check the actual subscription, not just the root URL returning 404.
    with urllib.request.urlopen(subscription, timeout=20) as response:
        body = response.read(1024 * 1024).decode().strip()
    try:
        decoded = base64.b64decode(body + "=" * (-len(body) % 4)).decode()
    except (ValueError, UnicodeError):
        decoded = body
    if state["uuid"] not in decoded:
        raise ValueError("HTTPS subscription did not contain the generated client")
    query = urllib.parse.urlencode({"type": "xhttp", "security": "reality", "encryption": "none",
                                   "path": "/xhttp", "mode": "auto", "sni": config["de"]["domain"],
                                   "fp": "chrome", "pbk": state["public_key"], "sid": state["short_id"], "spx": "/"})
    vpn_port = 56080 if role == "ru" else 58443
    return {"uuid": state["uuid"], "public_key": state["public_key"], "short_id": state["short_id"],
            "subscription": subscription, "link": f"vless://{state['uuid']}@{domain}:{vpn_port}?{query}#RU-DE"}


def main():
    os.umask(0o077)
    payload = json.load(sys.stdin)
    state = check(payload)
    result = {"ready": True} if payload["action"] == "check" else install(payload, state)
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Do not echo HTTP bodies, command arguments or config containing credentials.
        print(f"Install failed: {type(error).__name__}: " + (str(error) if isinstance(error, ValueError) else "check service logs / connectivity"), file=sys.stderr)
        sys.exit(1)
