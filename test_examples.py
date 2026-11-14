"""Consistency checks for the gaming / DNS / ad-block templates in examples/."""

import ipaddress
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parent
HAPP = json.loads((ROOT / "examples/happ-gaming.routing.json").read_text(encoding="utf-8"))
SERVER = json.loads((ROOT / "examples/ru-gaming-dns-adblock.xray.json").read_text(encoding="utf-8"))
RU_INBOUNDS = {"in-56079-tcp", "in-56080-tcp"}
# Categories confirmed in the Loyalsoldier geosite.dat used by Happ and 3x-ui.
KNOWN_GEOSITE = {"category-ru", "category-ads-all"}


def cidrs(values):
    return [ipaddress.ip_network(v) for v in values if not v.startswith("geoip:")]


class HappProfileTests(unittest.TestCase):
    def test_flags_are_strings(self):
        # Happ expects "true"/"false" strings, not JSON booleans.
        for key in ("GlobalProxy", "FakeDNS"):
            self.assertIn(HAPP[key], ("true", "false"))
        self.assertTrue(HAPP["LastUpdated"].isdigit())

    def test_dns_split(self):
        self.assertEqual(HAPP["DomesticDNSIP"], "77.88.8.8")
        self.assertEqual(HAPP["RemoteDNSType"], "DoH")
        self.assertEqual(HAPP["DnsHosts"]["cloudflare-dns.com"], HAPP["RemoteDNSIP"])

    def test_geosite_categories_exist(self):
        for value in HAPP["DirectSites"] + HAPP["ProxySites"] + HAPP["BlockSites"]:
            if value.startswith("geosite:"):
                self.assertIn(value.split(":", 1)[1], KNOWN_GEOSITE)

    def test_blocked_steam_community_stays_in_tunnel(self):
        host = "steamcommunity.com"
        for rule in HAPP["DirectSites"]:
            if rule.startswith("regexp:"):
                self.assertIsNone(re.search(rule[7:], host), rule)
            elif rule.startswith("domain:"):
                self.assertFalse(host == rule[7:] or host.endswith("." + rule[7:]), rule)
        self.assertIn("domain:" + host, HAPP["ProxySites"])

    def test_youtube_is_never_blocked(self):
        joined = " ".join(HAPP["BlockSites"])
        self.assertNotIn("youtube", joined)
        self.assertNotIn("googlevideo", joined)


class ServerTemplateTests(unittest.TestCase):
    rules = SERVER["rules_after_api"]

    def test_dns_queries_have_their_own_route(self):
        # The first RU outbound is to-vps2; unrouted DNS queries would leak there.
        first = self.rules[0]
        self.assertEqual(first["inboundTag"], [SERVER["dns"]["tag"]])
        self.assertEqual(first["outboundTag"], "direct")

    def test_rules_target_known_outbounds_and_inbounds(self):
        outbounds = {"direct"} | {o["tag"] for o in SERVER["outbounds_add"]}
        for rule in self.rules[1:]:
            self.assertIn(rule["outboundTag"], outbounds)
            self.assertLessEqual(set(rule["inboundTag"]), RU_INBOUNDS)

    def test_direct_resolves_through_xray_dns(self):
        # freedom.settings.domainStrategy is deprecated in Xray 26; sockopt is the new place.
        self.assertNotIn("domainStrategy", SERVER["outbound_direct_replace"]["settings"])
        self.assertEqual(SERVER["outbound_direct_replace"]["streamSettings"]["sockopt"]["domainStrategy"], "UseIPv4")
        self.assertEqual(SERVER["dns"]["queryStrategy"], "UseIPv4")


class SteamRangeTests(unittest.TestCase):
    def test_client_and_server_share_the_same_relay_ranges(self):
        server_ips = next(r["ip"] for r in SERVER["rules_after_api"] if "ip" in r)
        self.assertEqual(cidrs(HAPP["DirectIp"]), cidrs(server_ips))

    def test_ranges_are_public_and_not_overlapping(self):
        networks = cidrs(HAPP["DirectIp"])
        self.assertTrue(networks)
        self.assertTrue(all(n.is_global for n in networks))
        self.assertEqual(sorted(networks), list(ipaddress.collapse_addresses(networks)))


if __name__ == "__main__":
    unittest.main()
