"""Print the IPv4 ranges of Valve's Steam Datagram Relay (SDR) for CS2 and Dota 2.

CS2 and Dota 2 send their game UDP traffic to SDR relays by IP, without DNS, so a
domain rule never matches it. This script asks Valve's public API for the current
relay list, drops the China-only relays (Perfect World / Alibaba / Tencent), and prints
a compact CIDR list for Happ ``DirectIp`` or an Xray ``ip`` rule.

    py -3 tools/steam_sdr_ranges.py            # JSON list
    py -3 tools/steam_sdr_ranges.py --check examples/happ-gaming.routing.json
"""

import argparse
import ipaddress
import json
from pathlib import Path
import sys
from urllib.request import Request, urlopen

API = "https://api.steampowered.com/ISteamApps/GetSDRConfig/v1/?appid={}"
APPS = {730: "CS2", 570: "Dota 2"}
# Address blocks registered to Valve (AS32590) that host SDR relays. A relay inside one
# of these is covered by the whole block, so the list survives relays being renumbered.
VALVE_BLOCKS = [ipaddress.ip_network(n) for n in (
    "45.121.184.0/22", "103.10.124.0/23", "103.28.54.0/23", "146.66.152.0/21",
    "155.133.224.0/19", "162.254.192.0/21", "185.25.180.0/22", "205.196.6.0/24",
)]


def fetch(appid):
    request = Request(API.format(appid), headers={"User-Agent": "vpn-infrastructure-sdr/1"})
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def relay_networks(configs):
    networks = set()
    for config in configs:
        for pop in config.get("pops", {}).values():
            if "China" in pop.get("desc", ""):
                continue
            for relay in pop.get("relays", []):
                address = ipaddress.ip_address(relay["ipv4"])
                block = next((b for b in VALVE_BLOCKS if address in b), None)
                networks.add(block or ipaddress.ip_network(f"{address}/24", strict=False))
    return [str(n) for n in ipaddress.collapse_addresses(networks)]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", type=Path, help="Happ profile whose DirectIp must contain every range")
    args = parser.parse_args()
    ranges = relay_networks(fetch(appid) for appid in APPS)
    if not args.check:
        print(json.dumps(ranges, indent=2))
        return
    profile = json.loads(args.check.read_text(encoding="utf-8"))
    present = {ipaddress.ip_network(n) for n in profile["DirectIp"] if not n.startswith("geoip:")}
    missing = [r for r in ranges if not any(ipaddress.ip_network(r).subnet_of(p) for p in present)]
    if missing:
        sys.exit("Add to DirectIp: " + ", ".join(missing))
    print(f"OK: all {len(ranges)} SDR ranges are in {args.check}")


if __name__ == "__main__":
    main()
