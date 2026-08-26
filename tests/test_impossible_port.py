"""A controller port that does not exist on the switch is not a location.

Live fleet, 2026-08-18: seven `controller-path-mismatch` findings every
snapshot, all reading "learned on Chris Bedroom 150W8P port 10". That switch
is a US8P60 — its port_table has exactly eight entries, 1..8. Port 10 cannot
be where anything is plugged in.

This is the residual case the uplink far-end fix cannot catch: an impossible
port can never appear in `uplink_ports` either, so it slipped past that filter
precisely when the controller data was most obviously wrong. Across 925
snapshots the same speaker was attributed to Chris Bedroom p2 (correct, 737x),
Core US-24 p11, UDMGentlemen p10, and Chris Bedroom p10/p11 which do not exist.
"""
import unittest

from sonosdoctor import checks


ACCESS_PORTS = list(range(1, 9))          # US8P60: eight ports, no more
CORE_PORTS = list(range(1, 27))           # US-24 + 2 SFP

BOOST = "bb:bb:bb:bb:bb:01"
PLAYER = "cc:cc:cc:cc:cc:01"


def speaker(mac, ip, room, switch, port):
    return {"ip": ip, "mac": mac, "room": room, "tcp_1400_open": True,
            "ping": {"loss_pct": 0.0, "avg_ms": 2.0, "jitter_ms": 1.0},
            "channel": 6, "wifi_mode": "SONOSNET_MODE",
            "stp": {"root_prio": 0x1000, "root_mac": "28:70:4e:df:e3:7f",
                    "ports": []},
            "unifi": {"switch": switch, "sw_port": port}}


def fleet(player_switch, player_port, switch_ports=None):
    """Boost wired to Chris Bedroom p2; one wireless player behind it,
    learned by the controller wherever the caller says."""
    uni = {"available": True, "gateways": ["UDMGentlemen"], "uplink_ports": []}
    if switch_ports is not None:
        uni["switch_ports"] = switch_ports
    return {
        "generated": "2026-08-18T18:50:00-0400", "host": "test",
        "discovered_count": 2,
        "devices": [
            speaker(BOOST, "192.168.1.117", "Boost Chris Bed",
                    "Chris Bedroom 150W8P", 2),
            speaker(PLAYER, "192.168.1.106", "Living Room",
                    player_switch, player_port),
        ],
        "matrix": [],
        "bridge_points": {"Chris Bedroom 150W8P port 2": ["192.168.1.117"]},
        "mesh_tree": {
            BOOST: {"parent": None, "via": "lan", "depth": 0, "path_cost": 18},
            PLAYER: {"parent": BOOST, "via": "sonosnet", "depth": 1,
                     "path_cost": 258},
        },
        "unifi": uni,
    }


def codes(snap):
    return [f["code"] for f in checks.run_checks(snap)]


PORTS = {"Chris Bedroom 150W8P": ACCESS_PORTS,
         "Core Wired Rack US 24": CORE_PORTS}


class ImpossiblePort(unittest.TestCase):
    def test_port_that_does_not_exist_is_not_a_mismatch(self):
        # The live false positive: port 10 on an eight-port switch.
        snap = fleet("Chris Bedroom 150W8P", 10, PORTS)
        self.assertNotIn("controller-path-mismatch", codes(snap))

    def test_a_real_but_unexpected_port_still_fires(self):
        # Port 4 exists on that switch, so a disagreement there is still
        # worth reporting — the fix must not silence genuine findings.
        snap = fleet("Chris Bedroom 150W8P", 4, PORTS)
        self.assertIn("controller-path-mismatch", codes(snap))

    def test_missing_switch_ports_map_does_not_suppress(self):
        # Older stored snapshots carry no map. Absent means "unknown", never
        # "impossible" — the finding must survive so history stays readable.
        snap = fleet("Chris Bedroom 150W8P", 10, None)
        self.assertIn("controller-path-mismatch", codes(snap))

    def test_switch_absent_from_map_does_not_suppress(self):
        # A switch we have no port list for is unknown, not impossible.
        snap = fleet("Study Switch Lite 8 PoE", 4, PORTS)
        self.assertIn("controller-path-mismatch", codes(snap))


if __name__ == "__main__":
    unittest.main()
