"""Offline checks: input validation, routing and interrupted API requests."""

import copy
import json
import unittest
from unittest.mock import patch

import bootstrap
import bootstrap_remote as worker


class FakeAPI:
    def __init__(self):
        self.inbounds = []
        self.template = {"outbounds": [{"tag": "direct", "protocol": "freedom"}],
                         "routing": {"rules": [{"type": "field", "inboundTag": ["api"], "outboundTag": "api"},
                                                {"type": "field", "outboundTag": "direct"}]}}

    def call(self, path, data=None):
        if path.endswith("inbounds/list"):
            return self.inbounds
        if path.endswith("inbounds/add"):
            self.inbounds.append(dict(data, id=1, tag="actual-panel-tag"))
        elif path == "panel/api/xray/":
            assert data == {}, "Xray settings require POST"
            return {"xraySetting": copy.deepcopy(self.template)}
        elif path == "panel/api/xray/update":
            self.template = json.loads(data["xraySetting"])
        else:
            raise AssertionError(path)


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((bootstrap.ROOT / "install.example.json").read_text())
        self.state = {"uuid": "client-uuid", "private_key": "private", "public_key": "public",
                      "short_id": "1234abcd", "sub_id": "subscription"}
        self.payload = {"role": "ru", "config": self.config, "relay": self.state}

    def test_reject_shell_metacharacters_and_same_host(self):
        bootstrap.validate(self.config)
        for field, value in (("host", "1.2.3.4;id"), ("domain", "ok.net\nmalicious"), ("ssh_port", 0)):
            config = copy.deepcopy(self.config)
            config["ru"][field] = value
            with self.assertRaises(ValueError):
                bootstrap.validate(config)
        self.config["ru"]["host"] = self.config["de"]["host"]
        with self.assertRaises(ValueError):
            bootstrap.validate(self.config)

    def test_cascade_precedes_general_rules_and_preserves_api(self):
        api = FakeAPI()
        worker.configure_api(api, self.payload, self.state)
        rules = api.template["routing"]["rules"]
        self.assertEqual(rules[0]["outboundTag"], "api")
        self.assertEqual(rules[1], {"type": "field", "inboundTag": ["actual-panel-tag"], "outboundTag": "to-de-xhttp"})
        outbound = api.template["outbounds"][-1]
        self.assertEqual(outbound["settings"]["vnext"][0]["address"], self.config["de"]["host"])
        self.assertEqual(outbound["settings"]["vnext"][0]["users"][0]["id"], self.state["uuid"])
        self.assertNotIn("private_key", json.dumps(outbound))

    def test_retry_after_api_commit_does_not_duplicate(self):
        api = FakeAPI()
        worker.configure_api(api, self.payload, self.state)
        worker.configure_api(api, self.payload, self.state)
        self.assertEqual(len(api.inbounds), 1)
        self.assertEqual(sum(item["tag"] == "to-de-xhttp" for item in api.template["outbounds"]), 1)
        self.assertEqual(sum(item["outboundTag"] == "to-de-xhttp" for item in api.template["routing"]["rules"]), 1)

    def test_retry_refuses_changed_client(self):
        api = FakeAPI()
        worker.configure_api(api, self.payload, self.state)
        settings = json.loads(api.inbounds[0]["settings"])
        settings["clients"][0]["id"] = "changed"
        api.inbounds[0]["settings"] = json.dumps(settings)
        with self.assertRaisesRegex(ValueError, "modified"):
            worker.configure_api(api, self.payload, self.state)

    def test_ssh_transfers_worker_and_secrets_via_stdin(self):
        state = {"id": "deployment", "ru": {"password": "not-in-command"}}
        with patch("bootstrap.subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = '{"ready": true}'
            bootstrap.invoke(self.config, state, "ru", "check")
        args, kwargs = run.call_args
        self.assertLess(len(args[0][-1]), 1000)  # Windows command-line limit
        self.assertNotIn("not-in-command", str(args))
        envelope = json.loads(kwargs["input"])
        self.assertEqual(envelope["payload"]["credentials"]["password"], "not-in-command")
        self.assertIn("def install", envelope["installer"])


if __name__ == "__main__":
    unittest.main()
