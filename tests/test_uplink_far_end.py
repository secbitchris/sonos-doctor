"""Inter-switch links have TWO ends; UniFi only flags one of them.

`is_uplink` is set on the port of the DOWNSTREAM switch that faces up. The
port on the UPSTREAM switch facing back down carries every MAC behind that
switch and is not flagged at all. Live fleet, 2026-08-13: 98 of 98
`controller-path-mismatch` findings in 30 consecutive snapshots landed on
`Core Wired Rack US 24` ports 10 and 11 — the core-side ends of the links to
the two access switches hosting Boost Attic and Boost Chris Bed. Every MAC
learned there is legitimately behind that link, so every one of those
findings was noise.
"""
import unittest

from sonosdoctor import checks, unifi


# UniFi stat/device rows: a core switch and an access switch that uplinks
# into it on core port 11.
DEVICES = [
    {"mac": "aa:00:00:00:00:01", "name": "Core Wired Rack US 24",
     "type": "usw", "port_table": [{"port_idx": 25, "is_uplink": True}]},
    {"mac": "aa:00:00:00:00:02", "name": "Chris Bedroom 150W8P",
     "type": "usw", "port_table": [{"port_idx": 1, "is_uplink": True}],
     "uplink": {"uplink_mac": "aa:00:00:00:00:01", "uplink_remote_port": 11}},
]


class UplinkFarEnd(unittest.TestCase):
    def test_far_end_of_an_inter_switch_link_is_an_uplink_port(self):
        names = {d["mac"]: d["name"] for d in DEVICES}
        ports = unifi.uplink_port_pairs(DEVICES, names)
        self.assertIn(("Core Wired Rack US 24", 11), ports,
                      "core-side end of the link to Chris Bedroom 150W8P")

    def test_near_end_is_still_reported(self):
        names = {d["mac"]: d["name"] for d in DEVICES}
        ports = unifi.uplink_port_pairs(DEVICES, names)
        self.assertIn(("Chris Bedroom 150W8P", 1), ports)
        self.assertIn(("Core Wired Rack US 24", 25), ports)

    def test_uplink_to_an_unknown_device_is_skipped(self):
        devs = [{"mac": "aa:00:00:00:00:03", "name": "Orphan", "type": "usw",
                 "port_table": [],
                 "uplink": {"uplink_mac": "ff:ff:ff:ff:ff:ff",
                            "uplink_remote_port": 3}}]
        ports = unifi.uplink_port_pairs(devs, {d["mac"]: d["name"] for d in devs})
        self.assertEqual(ports, set())


def speaker(mac, ip, room, switch, port):
    return {"ip": ip, "mac": mac, "room": room, "tcp_1400_open": True,
            "ping": {"loss_pct": 0.0, "avg_ms": 2.0, "jitter_ms": 1.0},
            "channel": 6, "wifi_mode": "SONOSNET_MODE",
            "stp": {"root_prio": 0x1000, "root_mac": "28:70:4e:df:e3:7f",
                    "ports": []},
            "unifi": {"switch": switch, "sw_port": port}}


BOOST = "bb:bb:bb:bb:bb:01"
PLAYER = "cc:cc:cc:cc:cc:01"


def fleet(player_switch, player_port):
    """One Boost wired to Chris Bedroom 150W8P port 2, one wireless player
    behind it, learned by the controller wherever the caller says.

    `uplink_ports` is built from the controller device table by the same code
    that runs in production — the point of the fix is that DEVICES alone is
    enough to know core port 11 is an inter-switch link.
    """
    devices = [
        speaker(BOOST, "192.168.1.117", "Boost Chris Bed",
                "Chris Bedroom 150W8P", 2),
        speaker(PLAYER, "192.168.1.158", "Living Room",
                player_switch, player_port),
    ]
    names = {d["mac"]: d["name"] for d in DEVICES}
    return {
        "generated": "2026-08-13T10:00:00-0400", "host": "test",
        "discovered_count": 2, "devices": devices, "matrix": [],
        "bridge_points": {"Chris Bedroom 150W8P port 2": ["192.168.1.117"]},
        "mesh_tree": {
            BOOST: {"parent": None, "via": "lan", "depth": 0, "path_cost": 18},
            PLAYER: {"parent": BOOST, "via": "sonosnet", "depth": 1,
                     "path_cost": 258},
        },
        "unifi": {"available": True, "gateways": ["UDMGentlemen"],
                  "uplink_ports": sorted(
                      list(x) for x in unifi.uplink_port_pairs(DEVICES, names))},
    }


def codes(snap):
    return [f["code"] for f in checks.run_checks(snap)]


class ControllerPathMismatch(unittest.TestCase):
    def test_learned_on_far_end_of_an_uplink_is_not_a_mismatch(self):
        # The player sits behind Chris Bedroom 150W8P, whose link lands on
        # core port 11. Learning it there is correct L2 behaviour.
        snap = fleet("Core Wired Rack US 24", 11)
        self.assertNotIn("controller-path-mismatch", codes(snap))

    def test_learned_on_an_unexpected_access_port_still_fires(self):
        # A genuine second bridge or stale FDB entry must survive the fix.
        snap = fleet("Study Switch Lite 8 PoE", 4)
        self.assertIn("controller-path-mismatch", codes(snap))


if __name__ == "__main__":
    unittest.main()
