"""A device that STAYS gone must keep being reported.

Live 08-13: .140, .178 and .224 went unreachable (100% packet loss, port 1400
dead). `device-missing` named all three in snapshot 159 — and in snapshot 160,
with all three still gone, the page showed 5 findings and not one mentioned
them. The check compared each snapshot only against the immediately preceding
one, so once a device was absent from BOTH it stopped being newly-missing and
went quiet.

That is a monitoring tool reporting a TRANSITION while the reader takes it for
a STATE — the same defect family as controller-path-mismatch and
reboot-detected, but this one fails silent, which is the worst direction.
"""
import unittest

from sonosdoctor import checks


def snap(devices):
    return {"generated": "2026-08-13T13:10:00-0400", "host": "test",
            "discovered_count": len(devices), "devices": devices, "matrix": [],
            "mesh_tree": {}, "unifi": {"available": False}, "bridge_points": {}}


def dev(mac="94:9f:3e:82:64:38", ip="192.168.1.140", room="Pussy Palace"):
    return {"ip": ip, "mac": mac, "room": room, "tcp_1400_open": True,
            "channel": 6, "wifi_mode": "SONOSNET_MODE",
            "stp": {"root_prio": 0x1000, "root_mac": "28:70:4e:df:e3:7f",
                    "ports": []},
            "ping": {"loss_pct": 0.0, "avg_ms": 2.0, "jitter_ms": 1.0,
                     "min_ms": 0.8, "max_ms": 4.0}}


def codes(f):
    return [x["code"] for x in f]


class MissingPersists(unittest.TestCase):
    def test_still_reported_when_absent_from_both_snapshots(self):
        gone = snap([])
        known = {"94:9f:3e:82:64:38": {"room": "Pussy Palace",
                                       "ip": "192.168.1.140", "missing_for": 4}}
        f = checks.run_checks(gone, previous=gone, known=known)
        self.assertIn("device-missing", codes(f))

    def test_the_message_states_how_long_it_has_been_gone(self):
        gone = snap([])
        known = {"94:9f:3e:82:64:38": {"room": "Pussy Palace",
                                       "ip": "192.168.1.140", "missing_for": 4}}
        msg = [x for x in checks.run_checks(gone, previous=gone, known=known)
               if x["code"] == "device-missing"][0]["message"]
        self.assertIn("4", msg)

    def test_a_device_that_came_back_is_not_reported(self):
        here = snap([dev()])
        known = {"94:9f:3e:82:64:38": {"room": "Pussy Palace",
                                       "ip": "192.168.1.140", "missing_for": 0}}
        self.assertNotIn("device-missing",
                         codes(checks.run_checks(here, previous=here, known=known)))

    def test_the_first_disappearance_still_fires_without_known(self):
        # the original transition behaviour must survive
        prev = snap([dev()])
        cur = snap([])
        self.assertIn("device-missing", codes(checks.run_checks(cur, previous=prev)))

    def test_not_duplicated_when_both_paths_would_report_it(self):
        prev = snap([dev()])
        cur = snap([])
        known = {"94:9f:3e:82:64:38": {"room": "Pussy Palace",
                                       "ip": "192.168.1.140", "missing_for": 1}}
        f = [x for x in checks.run_checks(cur, previous=prev, known=known)
             if x["code"] == "device-missing"]
        self.assertEqual(len(f), 1)


if __name__ == "__main__":
    unittest.main()
