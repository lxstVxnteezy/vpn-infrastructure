"""Snapshot and recover the two VPN nodes. Never prints database or key material."""

import argparse
from contextlib import closing
import datetime
import gzip
import io
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request

ROLES = {"ru": (58291, 56079, 56080), "de": (58292, 58443, 58444, 58445)}
PANEL = Path("/usr/local/x-ui")
DB = Path("/etc/x-ui/x-ui.db")
UNIT = Path("/etc/systemd/system/x-ui.service")
DROP_IN = Path("/etc/systemd/system/x-ui.service.d/10-xui-sandbox.conf")
DEFAULTS = Path("/etc/default/x-ui")
BINARIES = {
    PANEL / name for name in (
        "x-ui", "x-ui.sh", "x-ui.service.debian", "x-ui.service.arch", "x-ui.service.rhel",
        "bin/LICENSE", "bin/README.md", "bin/xray-linux-amd64", "bin/mtg-linux-amd64",
        "bin/tuic-server", "bin/geoip.dat", "bin/geoip_IR.dat", "bin/geoip_RU.dat",
        "bin/geosite.dat", "bin/geosite_IR.dat", "bin/geosite_RU.dat",
    )
}
FILES = BINARIES | {DB, UNIT, DROP_IN, DEFAULTS}
REQUIRED = {DB, UNIT, PANEL / "x-ui", PANEL / "bin/xray-linux-amd64",
            PANEL / "bin/geoip.dat", PANEL / "bin/geosite.dat"}
MANIFEST = "manifest.json"
MAX_FILE = 384 * 1024 * 1024
MAX_ARCHIVE = 512 * 1024 * 1024
CADDYFILE = Path("/etc/caddy/Caddyfile")
LE_HOOK = Path("/etc/letsencrypt/renewal-hooks/deploy/restart-x-ui-for-subscription-cert")
DE_CERT_SERVICE = Path("/etc/systemd/system/vpn-cascade-cert.service")
DE_CERT_PATH = Path("/etc/systemd/system/vpn-cascade-cert.path")


def run(*command, **kwargs):
    return subprocess.run(command, check=True, **kwargs)


def db_copy(source, destination):
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
        with closing(sqlite3.connect(destination)) as copied:
            original.backup(copied)
    destination.chmod(0o600)


def check_database(db_file, role, domain):
    with closing(sqlite3.connect(db_file.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("pragma quick_check").fetchone() != ("ok",):
            raise ValueError("Invalid 3x-ui database")
        settings = dict(db.execute("select key,value from settings"))
        ports = {port for (port,) in db.execute("select port from inbounds")}
        if (settings.get("webListen") != "127.0.0.1"
                or settings.get("webPort") != str(ROLES[role][0])
                or settings.get("subPort") != "58446"
                or not set(ROLES[role][1:]).issubset(ports)):
            raise ValueError("Database does not match the VPN role and expected ports")
        if not all(domain in settings.get(key, "") for key in ("subCertFile", "subKeyFile")):
            raise ValueError("Database subscription certificate does not match the domain")
        return settings


def snapshot(role, domain):
    with tempfile.TemporaryDirectory(prefix="vpn-backup-") as directory:
        db_file = Path(directory) / "x-ui.db"
        db_copy(DB, db_file)
        check_database(db_file, role, domain)
        manifest = json.dumps({"format": 1, "role": role, "domain": domain, "arch": "x86_64",
                               "created_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}).encode()
        with gzip.GzipFile(fileobj=sys.stdout.buffer, mode="wb", compresslevel=3, mtime=0) as compressed, \
                tarfile.open(fileobj=compressed, mode="w|") as tar:
            metadata = tarfile.TarInfo(MANIFEST)
            metadata.size = len(manifest)
            metadata.mode = 0o600
            tar.addfile(metadata, io.BytesIO(manifest))
            for path in sorted(FILES):
                source = db_file if path == DB else path
                if source.is_file():
                    tar.add(source, arcname=path.as_posix().lstrip("/"))


def load_archive(path, role, domain, stage=None):
    allowed = {p.as_posix().lstrip("/") for p in FILES}
    seen = set()
    total = 0
    manifest = None
    with tarfile.open(path, "r|gz") as tar:
        for member in tar:
            name = member.name
            if name in seen or (name != MANIFEST and name not in allowed):
                raise ValueError("Archive contains duplicate or unsupported paths")
            if not member.isfile() or not 0 <= member.size <= MAX_FILE:
                raise ValueError("Archive contains an unsupported entry")
            seen.add(name)
            total += member.size
            if total > MAX_ARCHIVE:
                raise ValueError("Archive exceeds size limit")
            with tar.extractfile(member) as source:
                if name == MANIFEST:
                    if member.size > 4096:
                        raise ValueError("Archive manifest exceeds size limit")
                    manifest = json.load(source)
                elif stage is not None:
                    destination = stage / name
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with destination.open("xb") as output:
                        shutil.copyfileobj(source, output)
                    destination.chmod(0o700 if member.mode & 0o111 else 0o600)
                else:
                    while source.read(1024 * 1024):
                        pass
    if not isinstance(manifest, dict) or any(manifest.get(k) != v for k, v in {
        "format": 1, "role": role, "domain": domain, "arch": "x86_64",
    }.items()):
        raise ValueError("Archive was created for a different role, domain, or architecture")
    if not {p.as_posix().lstrip("/") for p in REQUIRED}.issubset(seen):
        raise ValueError("Archive is missing required files")
    return seen - {MANIFEST}


def service(*args, **kwargs):
    return run("systemctl", *args, **kwargs)


def atomic_copy(source, destination, mode=None):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        shutil.copy2(source, temporary)
        if mode is not None:
            temporary.chmod(mode)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def certificate_ready(cert, key, domain):
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        for check in (("-checkend", "3600"), ("-checkhost", domain)):
            result = run("openssl", "x509", "-in", str(cert), "-noout", *check,
                         capture_output=True, text=True)
            if "does NOT match" in result.stdout:
                return False
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


def wait_for(check, seconds, description):
    for _ in range(seconds):
        if check():
            return
        time.sleep(1)
    raise ValueError(description)


def listeners():
    raw = run("ss", "-Hlntu", capture_output=True, text=True).stdout
    return {(line.split()[0], line.split()[4].rsplit(":", 1)[-1])
            for line in raw.splitlines() if len(line.split()) >= 5}


def fresh_certificates(role, domain, email):
    os.environ["DEBIAN_FRONTEND"] = "noninteractive"
    if role == "ru":
        cert_dir = Path("/etc/letsencrypt/live") / domain
        pair = (cert_dir / "fullchain.pem", cert_dir / "privkey.pem")
        run("apt-get", "update", stdout=sys.stderr)
        run("apt-get", "install", "-y", "certbot", "ca-certificates", "openssl", stdout=sys.stderr)
        if not certificate_ready(*pair, domain):
            if ("tcp", "80") in listeners():
                raise ValueError("Fresh RU needs TCP 80 free for Certbot standalone")
            run("certbot", "certonly", "--standalone", "--non-interactive", "--agree-tos",
                "--email", email, "--cert-name", domain, "-d", domain, stdout=sys.stderr)
        LE_HOOK.parent.mkdir(parents=True, exist_ok=True)
        if not LE_HOOK.exists():
            LE_HOOK.write_text("#!/bin/sh\nsystemctl try-restart x-ui.service\n")
            LE_HOOK.chmod(0o755)
        service("enable", "--now", "certbot.timer", stdout=sys.stderr)
        return pair

    content = ("{\n    email " + email + "\n"
               "    acme_ca https://acme-v02.api.letsencrypt.org/directory\n}\n"
               + domain + ' {\n    respond "OK" 200\n}\n')
    already_configured = CADDYFILE.is_file() and CADDYFILE.read_text() == content
    if not already_configured:
        if CADDYFILE.exists() or listeners() & {("tcp", "80"), ("tcp", "443")}:
            raise ValueError("Fresh DE requires unused TCP 80/443 and no existing Caddy configuration")
        run("apt-get", "update", stdout=sys.stderr)
        run("apt-get", "install", "-y", "caddy", "ca-certificates", "openssl", stdout=sys.stderr)
        CADDYFILE.write_text(content)
        CADDYFILE.chmod(0o644)
    service("enable", "caddy", stdout=sys.stderr)
    service("restart", "caddy", stdout=sys.stderr)
    cert_dir = Path("/var/lib/caddy/.local/share/caddy/certificates/acme-v02.api.letsencrypt.org-directory") / domain
    pair = (cert_dir / f"{domain}.crt", cert_dir / f"{domain}.key")
    wait_for(lambda: certificate_ready(*pair, domain), 120,
             "Caddy did not acquire the certificate. Check DNS, port 80/443 and journalctl -u caddy.")
    return pair


def prepare_database(db_file, role, pair, de_host):
    with closing(sqlite3.connect(db_file)) as db, db:
        for k, path in zip(("subCertFile", "subKeyFile"), pair):
            db.execute("update settings set value=? where key=?", (str(path), k))
        if role == "de":
            for port, raw in db.execute("select port,stream_settings from inbounds where port in (58444,58445)"):
                settings = json.loads(raw)
                for certificate in settings["tlsSettings"]["certificates"]:
                    certificate["certificateFile"], certificate["keyFile"] = map(str, pair)
                db.execute("update inbounds set stream_settings=? where port=?", (json.dumps(settings), port))
        if role == "ru":
            raw = db.execute("select value from settings where key='xrayTemplateConfig'").fetchone()[0]
            template = json.loads(raw)
            outbound = next(o for o in template["outbounds"] if o["tag"] == "to-de-xhttp")
            settings = outbound["settings"]
            endpoints = settings.get("vnext", [settings])
            if len(endpoints) != 1 or str(endpoints[0].get("port")) != "58443":
                raise ValueError("Unexpected address layout for the RU → DE outbound")
            endpoints[0]["address"] = de_host
            db.execute("update settings set value=? where key='xrayTemplateConfig'", (json.dumps(template),))


def install_de_reload(pair):
    DE_CERT_SERVICE.write_text(
        "[Unit]\nDescription=Reload 3x-ui after Caddy certificate renewal\n"
        "[Service]\nType=oneshot\nExecStart=/bin/systemctl try-restart x-ui.service\n"
    )
    DE_CERT_PATH.write_text(
        "[Unit]\nDescription=Watch Caddy VPN certificate directory\n"
        f"[Path]\nPathChanged={pair[0].parent}\nUnit={DE_CERT_SERVICE.name}\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )
    for path in (DE_CERT_SERVICE, DE_CERT_PATH):
        path.chmod(0o644)
    service("daemon-reload")
    service("enable", "--now", DE_CERT_PATH.name, stdout=sys.stderr)


def node_ready(role):
    expected = {("tcp", str(port)) for port in (*ROLES[role], 58446)}
    if role == "de":
        expected.remove(("tcp", "58445"))
        expected.add(("udp", "58445"))
    active = subprocess.run(["systemctl", "is-active", "--quiet", "x-ui"]).returncode == 0
    return active and expected.issubset(listeners())


def status(role, domain):
    if not node_ready(role):
        raise ValueError(f"{role}: 3x-ui or a required listener is unavailable")
    check_database(DB, role, domain)
    try:
        with urllib.request.urlopen(f"https://{domain}:58446/", timeout=8) as response:
            code = response.status
    except urllib.error.HTTPError as error:
        code = error.code
    if code >= 500:
        raise ValueError(f"{role}: subscription HTTPS returned HTTP {code}")
    print(f"{role}: x-ui active, listeners present, subscription HTTPS HTTP {code}", flush=True)


def recover(role, domain, fresh, email, de_host):
    existing = DB.exists()
    if fresh == existing:
        raise ValueError("Use fresh only on a VPS without a 3x-ui database")
    with tempfile.TemporaryDirectory(prefix="vpn-restore-") as directory:
        workspace = Path(directory)
        archive = workspace / "snapshot.tar.gz"
        with archive.open("xb") as output:
            remaining = MAX_ARCHIVE
            while block := sys.stdin.buffer.read(1024 * 1024):
                remaining -= len(block)
                if remaining < 0:
                    raise ValueError("Compressed archive exceeds size limit")
                output.write(block)
        stage = workspace / "incoming"
        files = load_archive(archive, role, domain, stage)
        db_relative = DB.as_posix().lstrip("/")
        incoming_db = stage / db_relative
        settings = check_database(incoming_db, role, domain)
        pair = tuple(Path(settings[k]) for k in ("subCertFile", "subKeyFile"))
        if fresh:
            if not re.fullmatch(r"[A-Za-z0-9_.+%-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", email):
                raise ValueError("Fresh restore needs an ACME email in inventory.json")
            pair = fresh_certificates(role, domain, email)
            prepare_database(incoming_db, role, pair, de_host)
        if not certificate_ready(*pair, domain):
            raise ValueError("Target subscription TLS certificate is unavailable or invalid")

        rollback = workspace / "rollback"
        applied = []
        if existing:
            service("stop", "x-ui")
        try:
            for name in sorted(files, key=lambda item: item != db_relative):
                target = Path("/") / name
                if target.is_symlink():
                    raise ValueError(f"Refusing to replace symlink {target}")
                saved = rollback / name
                if target.is_file():
                    saved.parent.mkdir(parents=True, exist_ok=True)
                    if target == DB:
                        db_copy(DB, saved)
                        for suffix in ("-wal", "-shm"):
                            Path(str(DB) + suffix).unlink(missing_ok=True)
                    else:
                        shutil.copy2(target, saved)
                applied.append((target, saved))
                mode = 0o600 if target in (DB, DEFAULTS) else (
                    0o644 if target in (UNIT, DROP_IN) else None
                )
                atomic_copy(stage / name, target, mode)
            service("daemon-reload")
            service("start", "x-ui")
            wait_for(lambda: node_ready(role), 25, "Restored node did not open all required ports")
            status(role, domain)
            service("enable", "x-ui", stdout=sys.stderr)
            if fresh and role == "de":
                install_de_reload(pair)
        except BaseException:
            subprocess.run(["systemctl", "stop", "x-ui"], check=False)
            if any(target == DB for target, _ in applied):
                for suffix in ("-wal", "-shm"):
                    Path(str(DB) + suffix).unlink(missing_ok=True)
            for target, saved in reversed(applied):
                if saved.exists():
                    atomic_copy(saved, target)
                else:
                    target.unlink(missing_ok=True)
            service("daemon-reload")
            if existing:
                service("start", "x-ui")
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("backup", "status", "restore", "fresh"))
    parser.add_argument("role", choices=ROLES)
    parser.add_argument("domain")
    parser.add_argument("email", nargs="?", default="")
    parser.add_argument("de_host", nargs="?", default="")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,}", args.domain):
        raise ValueError("Invalid VPN domain")
    if os.uname().machine != "x86_64" or os.geteuid() != 0:
        raise ValueError("Run the remote program as root on Linux x86_64")
    os.umask(0o077)
    if args.action == "backup":
        snapshot(args.role, args.domain)
    elif args.action == "status":
        status(args.role, args.domain)
    else:
        if args.action == "fresh" and args.role == "ru":
            import ipaddress
            ipaddress.IPv4Address(args.de_host)
        recover(args.role, args.domain, args.action == "fresh", args.email, args.de_host)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, sqlite3.Error, tarfile.TarError, subprocess.SubprocessError) as error:
        sys.exit(f"VPN operation failed: {type(error).__name__}: {error}")
