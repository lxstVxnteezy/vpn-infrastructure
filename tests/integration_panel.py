"""Disposable Linux container only: real release, API, Xray config and subscription.

Does not exercise systemd, public ACME, provider firewall or a two-VPS data path.
"""
import base64
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import time
import urllib.request
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bootstrap_remote as worker


def main():
    if not Path("/.dockerenv").exists():
        raise SystemExit("Run only in a disposable Docker container")
    if not worker.PANEL.exists():
        worker.download_panel()
    # Reset only this test container's database between independent test runs.
    for path in worker.DB.parent.glob("x-ui.db*"):
        path.unlink()
    credentials = {"username": "test-admin", "password": secrets.token_urlsafe(24), "path": "/test-panel/"}
    subprocess.run([str(worker.PANEL / "x-ui"), "setting", "-username", credentials["username"],
                    "-password", credentials["password"], "-listenIP", "127.0.0.1", "-port", "58291",
                    "-webBasePath", credentials["path"]], cwd=worker.PANEL, check=True, stdout=subprocess.DEVNULL)
    worker.setting_values({"subEnable": "true", "subListen": "127.0.0.1", "subPort": "58446", "subPath": "/sub/"})
    keys = subprocess.check_output([str(worker.PANEL / "bin/xray-linux-amd64"), "x25519"], text=True)
    keys = dict(line.split(":", 1) for line in keys.splitlines() if ":" in line)
    state = {"uuid": str(uuid.uuid4()), "private_key": keys.get("PrivateKey", keys.get("Private key", "")).strip(),
             "public_key": keys.get("Password (PublicKey)", keys.get("Password", keys.get("PublicKey", keys.get("Public key", "")))).strip(),
             "short_id": secrets.token_hex(8), "sub_id": secrets.token_hex(16)}
    assert state["private_key"] and state["public_key"], repr(list(keys))
    config = json.loads((Path(__file__).resolve().parents[1] / "install.example.json").read_text())
    process = subprocess.Popen([str(worker.PANEL / "x-ui")], cwd=worker.PANEL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                api = worker.PanelAPI(58291, credentials)
                break
            except OSError:
                time.sleep(1)
        else:
            raise AssertionError("Panel never became available")
        payload = {"role": "ru", "config": config, "relay": state}
        worker.configure_api(api, payload, state)
        worker.configure_api(api, payload, state)
        process.terminate()
        process.wait(timeout=15)
        process = subprocess.Popen([str(worker.PANEL / "x-ui")], cwd=worker.PANEL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(4)
        subprocess.run([str(worker.PANEL / "bin/xray-linux-amd64"), "run", "-test", "-config", str(worker.PANEL / "bin/config.json")], cwd=worker.PANEL, check=True)
        api = worker.PanelAPI(58291, credentials)
        assert len(api.call("panel/api/inbounds/list")) == 1
        url = "http://127.0.0.1:58446/sub/" + state["sub_id"]
        with urllib.request.urlopen(url, timeout=10) as response:
            raw = response.read().decode().strip()
        decoded = base64.b64decode(raw + "=" * (-len(raw) % 4)).decode()
        assert state["uuid"] in decoded
        assert "ru.example.net:56080" in decoded
        assert "pbk=" + state["public_key"] in decoded
        print("PASS: release digest, real panel login, inbound API, routing API, restart, Xray validation, subscription and retry")
    finally:
        process.terminate()
        process.wait(timeout=15)


if __name__ == "__main__":
    main()
