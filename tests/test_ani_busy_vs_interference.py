"""ANI alone is not evidence of interference.

Adaptive Noise Immunity rises against anything the radio must arbitrate
around — including legitimate neighbour traffic. Live 08-13, ANI ranked by
strong-neighbour count, not by noise:

  ANI 9  12 strong nbrs  -100 dBm  The Mula Room .218
  ANI 9   9              -100 dBm  The Mula Room .124
  ANI 9   8               -99 dBm  Boost Studio      <- already exempted
  ANI 9  10              -107 dBm  Boost Chris Bed   <- already exempted
  ...
  ANI 6   1              -100 dBm  TV Room
  ANI 5   1              -100 dBm  TV Room

covariance(ANI, strong neighbours) = +2.75, and every noise floor is pristine
(-95 to -107 dBm). Nothing was interfering with anything.

The check ALREADY knew busy radios run hot — it exempts Boosts at ANI 8-9
"by design (radio always busy)". But it exempted by MODEL while the actual
driver is measured busy-ness, so .218 — a busier hub than either exempted
Boost — was reported as "fighting sustained 2.4 GHz interference" in 98% of
snapshots. That message sent a real search for an interferer that does not
exist. Exempt on the measurement, not the model.
"""
import unittest

from sonosdoctor import checks

QUIET = -100
NOISY = -80


def dev(ani, mac, noise=QUIET, model="Sonos One", room="R"):
    return {"ip": "192.168.1." + mac[-2:], "mac": mac, "room": room,
            "model": model, "tcp_1400_open": True, "channel": 6,
            "wifi_mode": "SONOSNET_MODE", "ani": ani, "noise_floor": noise,
            "stp": {"root_prio": 0x1000, "root_mac": "28:70:4e:df:e3:7f",
                    "ports": []},
            "ping": {"loss_pct": 0.0, "avg_ms": 2.0, "jitter_ms": 1.0,
                     "min_ms": 0.8, "max_ms": 4.0}}


def snap(devices, edges):
    return {"generated": "2026-08-13T15:00:00-0400", "host": "test",
            "discovered_count": len(devices), "devices": devices,
            "matrix": edges, "mesh_tree": {}, "unifi": {"available": False},
            "bridge_points": {}}


def edges_from(mac, n_strong):
    return [{"src_mac": mac, "dst_mac": f"ff:ff:ff:ff:ff:{i:02x}",
             "from_db": 45, "to_db": 45, "stp": 3, "dst_resolved": False}
            for i in range(n_strong)]


def codes(devices, edges):
    return [f["code"] for f in checks.run_checks(snap(devices, edges))]


class BusyRadioIsNotInterference(unittest.TestCase):
    MAC = "aa:aa:aa:aa:aa:18"

    def test_maxed_ani_on_a_busy_hub_with_a_quiet_floor_is_not_reported(self):
        # The Mula Room .218: ANI 9, 12 strong neighbours, -100 dBm
        self.assertNotIn("high-ani",
                         codes([dev(9, self.MAC)], edges_from(self.MAC, 12)))

    def test_maxed_ani_on_a_QUIET_node_is_still_reported(self):
        # few neighbours to arbitrate against, yet ANI pinned — anomalous
        self.assertIn("high-ani",
                      codes([dev(9, self.MAC)], edges_from(self.MAC, 1)))

    def test_maxed_ani_with_a_RAISED_noise_floor_is_still_reported(self):
        # corroborated by an independent measurement — real interference
        self.assertIn("high-ani",
                      codes([dev(9, self.MAC, noise=NOISY)],
                            edges_from(self.MAC, 12)))

    def test_bridges_remain_exempt(self):
        self.assertNotIn("high-ani",
                         codes([dev(9, self.MAC, model="Sonos Boost")],
                               edges_from(self.MAC, 8)))

    def test_no_matrix_data_falls_back_to_reporting(self):
        # never go silent just because busy-ness could not be measured
        self.assertIn("high-ani", codes([dev(9, self.MAC)], []))


if __name__ == "__main__":
    unittest.main()
