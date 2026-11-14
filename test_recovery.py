"""Checks for archive validation and the database changes made on a fresh VPS."""

import io
import json
import shlex
import subprocess
import sys
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import unittest

import deploy
import remote


class RecoveryTests(unittest.TestCase):
    def make_archive(self, destination, extra=None):
        def add(tar, name, value, mode=0o600):
            entry = tarfile.TarInfo(name)
            entry.size = len(value)
            entry.mode = mode
            tar.addfile(entry, io.BytesIO(value))

        manifest = {"format": 1, "role": "ru", "domain": "ru.example.net", "arch": "x86_64"}
        with tarfile.open(destination, "w:gz") as tar:
            add(tar, remote.MANIFEST, json.dumps(manifest).encode())
            for required in remote.REQUIRED:
                add(tar, required.as_posix().lstrip("/"), b"fixture", 0o700)
            if extra:
                add(tar, extra, b"unexpected")

    def test_archive_role_and_allowlist(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "snapshot.tar.gz"
            self.make_archive(archive)
            remote.load_archive(archive, "ru", "ru.example.net", root / "stage")
            self.assertTrue((root / "stage" / "etc" / "x-ui" / "x-ui.db").exists())
            with self.assertRaisesRegex(ValueError, "different role"):
                remote.load_archive(archive, "de", "ru.example.net")
            self.make_archive(archive, "../outside")
            with self.assertRaisesRegex(ValueError, "unsupported paths"):
                remote.load_archive(archive, "ru", "ru.example.net", root / "second-stage")
            self.assertFalse((root / "outside").exists())

    def test_fresh_ru_targets_new_de_ip(self):
        with tempfile.TemporaryDirectory() as directory:
            db_file = Path(directory) / "x-ui.db"
            with sqlite3.connect(db_file) as db:
                db.execute("create table settings (key text, value text)")
                db.executemany("insert into settings values (?,?)", [
                    ("subCertFile", "old-cert"), ("subKeyFile", "old-key"),
                    ("xrayTemplateConfig", json.dumps({"outbounds": [
                        {"tag": "direct"},
                        {"tag": "to-de-xhttp", "settings": {"address": "192.0.2.10", "port": 58443}},
                    ]})),
                ])
            remote.prepare_database(db_file, "ru", (Path("/cert"), Path("/key")), "192.0.2.20")
            with db:
                values = dict(db.execute("select key,value from settings"))
            db.close()
            self.assertEqual(values["subCertFile"], str(Path("/cert")))
            outbounds = json.loads(values["xrayTemplateConfig"])["outbounds"]
            self.assertEqual(outbounds[0], {"tag": "direct"})
            self.assertEqual(outbounds[1]["settings"], {"address": "192.0.2.20", "port": 58443})


class RemoteCommandTests(unittest.TestCase):
    def test_python_command_survives_quotes_and_arguments(self):
        code = "import sys\nprint(repr(sys.argv[1:]))  # it's \"quoted\" \\ text\n" * 50
        command = deploy.python_command(code, "status", "ru", "it's a \"domain\"", "")
        argv = shlex.split(command)
        self.assertEqual(argv[0], "python3")
        self.assertNotIn("'", argv[3])  # base64 payload: nothing for a shell or ssh to mangle
        self.assertNotIn('"', argv[3])
        output = subprocess.run([sys.executable] + argv[1:], capture_output=True, text=True, check=True).stdout
        self.assertEqual(output.splitlines()[0], repr(["status", "ru", "it's a \"domain\"", ""]))
        self.assertEqual(len(output.splitlines()), 50)

    def test_remote_py_command_fits_windows_limit(self):
        command = deploy.python_command((deploy.ROOT / "remote.py").read_text(encoding="utf-8"), "status", "de", "x", "", "")
        self.assertLess(len(command), 16000)


if __name__ == "__main__":
    unittest.main()
