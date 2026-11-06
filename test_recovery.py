"""Checks for archive validation and the database changes made on a fresh VPS."""

import io
import json
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import unittest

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


if __name__ == "__main__":
    unittest.main()
