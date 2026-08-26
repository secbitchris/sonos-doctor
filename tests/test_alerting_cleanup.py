"""One condition, one finding — measured, not guessed.

Live 08-13, last 20-30 snapshots: 11 findings per snapshot on a network whose
real standing problems number two. The volume was structural, not incidental:

  high-jitter + tail-only-latency        27 of 27   ALWAYS together
  link-up-but-dead + port-1400-closed     2 of 2    ALWAYS together
  multiple-bridge-points                 20 of 20 snapshots, always healthy

The first two are duplicates BY CONSTRUCTION — tail-only-latency requires
jitter > threshold, and link-up-but-dead requires tcp_1400_open is False,
which is exactly what port-1400-closed fires on. The third is a permanent
fact, true and fine in every snapshot ever taken.

⭐ This is de-duplication, NOT suppression. The operator's standing rule
(see store._mark_provisional) is that a real problem stays visible the instant
it is seen and the page states its confidence — suppression trades a real
alert for a quiet dashboard. Nothing here hides a condition: each collapse
keeps the MORE SPECIFIC finding, which carries the better action.
"""
import unittest

from sonosdoctor import checks


def snap(devices, **kw):
    s = {"generated": "2026-08-13T14:00:00-0400", "host": "test",
         "discovered_count": len(devices), "devices": devices, "matrix": [],
         "mesh_tree": {}, "unifi": {"available": False}, "bridge_points": {}}
    s.update(kw)
    return s


def dev(**kw):
    d = {"ip": "192.168.1.50", "mac": "aa:aa:aa:aa:aa:01", "room": "Test",
         "tcp_1400_open": True, "channel": 6, "wifi_mode": "SONOSNET_MODE",
         "stp": {"root_prio": 0x1000, "root_mac": "28:70:4e:df:e3:7f",
                 "ports": []},
         "ping": {"loss_pct": 0.0, "avg_ms": 2.0, "jitter_ms": 1.0,
                  "min_ms": 0.8, "max_ms": 4.0}}
    d.update(kw)
    return d


def codes(devices, **kw):
    return [f["code"] for f in checks.run_checks(snap(devices, **kw))]


class OneConditionOneFinding(unittest.TestCase):
    def test_tail_only_replaces_the_generic_jitter_warning(self):
        # the specific diagnosis carries the action; the generic one does not
        c = codes([dev(ping={"loss_pct": 0.0, "avg_ms": 356.0, "max_ms": 943.0,
                             "min_ms": 0.78, "jitter_ms": 376.0})])
        self.assertIn("tail-only-latency", c)
        self.assertNotIn("high-jitter", c)

    def test_jitter_without_the_tail_signature_still_warns(self):
        # a RAISED floor is a different failure and must keep its warning
        c = codes([dev(ping={"loss_pct": 0.0, "avg_ms": 1557.0, "max_ms": 2914.0,
                             "min_ms": 839.0, "jitter_ms": 661.0})])
        self.assertIn("high-jitter", c)
        self.assertNotIn("tail-only-latency", c)

    def test_jitter_still_warns_when_min_max_are_unavailable(self):
        # older snapshots have no floor recorded — must not go silent
        c = codes([dev(ping={"loss_pct": 0.0, "avg_ms": 95.5, "jitter_ms": 105.3})])
        self.assertIn("high-jitter", c)

    def test_link_up_but_dead_replaces_the_bare_port_warning(self):
        c = codes([dev(tcp_1400_open=False, unifi={"uptime": 500})])
        self.assertIn("link-up-but-dead", c)
        self.assertNotIn("port-1400-closed", c)

    def test_port_closed_alone_still_fires_without_controller_data(self):
        c = codes([dev(tcp_1400_open=False)])
        self.assertIn("port-1400-closed", c)


class BridgePointsOnlyWhenItMatters(unittest.TestCase):
    """The message already says it: healthy ONLY while STP is healthy."""

    BP = {"Attic 16-PoE port 9": ["192.168.1.186"],
          "Chris Bedroom 150W8P port 2": ["192.168.1.117"],
          "Studio US-8-150W port 5": ["192.168.1.202"]}

    def test_silent_while_stp_is_healthy(self):
        self.assertNotIn("multiple-bridge-points",
                         codes([dev()], bridge_points=self.BP))

    def test_fires_when_stp_is_NOT_healthy(self):
        # redundant L2 paths are only safe while the election is sane
        bad = dev(stp={"root_prio": 32768, "root_mac": "aa:aa:aa:aa:aa:01",
                       "ports": []})
        c = codes([bad], bridge_points=self.BP)
        self.assertIn("multiple-bridge-points", c)


class AsymmetryNeedsAMarginalSide(unittest.TestCase):
    """A 15 dB gap between two STRONG links is not a problem.

    Live: TV Room .120 reads 85/70 dB and was flagged; Dining Room .151 reads
    49/32 dB, where 32 dB is genuinely marginal. The flat threshold could not
    tell them apart.
    """

    def _pair(self, near, far):
        a = dev(mac="aa:aa:aa:aa:aa:01", ip="192.168.1.50", room="Child")
        b = dev(mac="bb:bb:bb:bb:bb:01", ip="192.168.1.51", room="Parent")
        return snap([a, b],
                    mesh_tree={"aa:aa:aa:aa:aa:01": {
                        "parent": "bb:bb:bb:bb:bb:01", "via": "sonosnet",
                        "depth": 1, "path_cost": 200},
                        "bb:bb:bb:bb:bb:01": {"parent": None, "via": "lan",
                                              "depth": 0, "path_cost": 18}},
                    matrix=[{"src_mac": "aa:aa:aa:aa:aa:01",
                             "dst_mac": "bb:bb:bb:bb:bb:01",
                             "from_db": near, "to_db": far, "stp": 4,
                             "dst_resolved": True},
                            {"src_mac": "bb:bb:bb:bb:bb:01",
                             "dst_mac": "aa:aa:aa:aa:aa:01",
                             "from_db": far, "to_db": near, "stp": 4,
                             "dst_resolved": True}])

    def test_marginal_quiet_side_still_fires(self):
        f = [x["code"] for x in checks.run_checks(self._pair(49, 32))]
        self.assertIn("asymmetric-path", f)

    def test_two_strong_links_do_not_fire(self):
        f = [x["code"] for x in checks.run_checks(self._pair(85, 70))]
        self.assertNotIn("asymmetric-path", f)


if __name__ == "__main__":
    unittest.main()
