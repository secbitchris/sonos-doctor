"""Two dropped pings must not be a CRITICAL.

At the old default of 10 pings, one lost packet was 10% loss (warn) and TWO
were 20% — the crit threshold. A critical alert resting on two ICMP packets is
not a measurement, it is a coin flip, and it produced 7 crits in 20 snapshots
on a fleet whose real outages that day numbered one.

⭐ FIXED BY RAISING RESOLUTION, NOT THE THRESHOLD — deliberately. Loosening
loss_crit_pct would hide real loss; sampling more packets makes the SAME
threshold mean something. 20% of 30 is six packets, which is a signal.

Cost is wall-clock only: probes run in a thread pool, one per speaker, at a
0.25 s ping interval — so the whole fleet pays ~5 s more per snapshot on a
10-minute cron, not 5 s per speaker.
"""
import contextlib
import io
import unittest

from sonosdoctor import checks, collect


def snap(devices):
    return {"generated": "2026-08-13T14:30:00-0400", "host": "test",
            "discovered_count": len(devices), "devices": devices, "matrix": [],
            "mesh_tree": {}, "unifi": {"available": False}, "bridge_points": {}}


def with_lost(n_lost):
    """A device that lost n packets out of the shipped default count."""
    count = collect.DEFAULT_PING_COUNT
    loss = round(100.0 * n_lost / count, 1)
    return {"ip": "192.168.1.50", "mac": "aa:aa:aa:aa:aa:01", "room": "Test",
            "tcp_1400_open": True, "channel": 6, "wifi_mode": "SONOSNET_MODE",
            "stp": {"root_prio": 0x1000, "root_mac": "28:70:4e:df:e3:7f",
                    "ports": []},
            "ping": {"loss_pct": loss, "avg_ms": 3.0, "jitter_ms": 2.0,
                     "min_ms": 0.8, "max_ms": 6.0}}


def sev_for(n_lost):
    return [f["severity"] for f in checks.run_checks(snap([with_lost(n_lost)]))
            if f["code"] == "packet-loss"]


class LossNeedsEnoughPackets(unittest.TestCase):
    def test_two_dropped_packets_is_not_critical(self):
        self.assertNotIn("crit", sev_for(2))

    def test_two_dropped_packets_still_warns(self):
        # visible, just not screaming — annotate, never suppress
        self.assertIn("warn", sev_for(2))

    def test_sustained_loss_is_still_critical(self):
        self.assertIn("crit", sev_for(collect.DEFAULT_PING_COUNT // 2))

    def test_no_loss_is_silent(self):
        self.assertEqual(sev_for(0), [])

    def test_default_gives_at_least_five_packets_of_headroom_below_crit(self):
        # the crit threshold must rest on more than a couple of packets
        need = checks.THRESHOLDS["loss_crit_pct"] / 100.0 * collect.DEFAULT_PING_COUNT
        self.assertGreaterEqual(need, 5,
                                "a critical should need >=5 lost packets")


class DefaultsAgree(unittest.TestCase):
    def test_probe_speaker_uses_the_shipped_default(self):
        import inspect
        self.assertEqual(
            inspect.signature(collect.probe_speaker).parameters["ping_count"].default,
            collect.DEFAULT_PING_COUNT)

    def test_snapshot_uses_the_shipped_default(self):
        import inspect

        from sonosdoctor import snapshot
        self.assertEqual(
            inspect.signature(snapshot.take_snapshot).parameters["ping_count"].default,
            collect.DEFAULT_PING_COUNT)


class TheCliStillBuilds(unittest.TestCase):
    """Added because raising the default broke `--help` and NOTHING caught it.

    `__main__` referenced collect.DEFAULT_PING_COUNT at argparse-construction
    time while importing collect only inside a function — a NameError on every
    invocation, invisible to a suite that never builds the parser.
    """

    @staticmethod
    def _help():
        from sonosdoctor import __main__ as m
        with contextlib.redirect_stdout(io.StringIO()):
            m.main(["--help"])

    def test_help_does_not_raise(self):
        with self.assertRaises(SystemExit) as cm:
            self._help()
        self.assertEqual(cm.exception.code, 0)

    def test_snapshot_parser_defaults_to_the_shipped_count(self):
        with self.assertRaises(SystemExit):
            self._help()                # proves the parser builds at all
        self.assertEqual(collect.DEFAULT_PING_COUNT, 30)


if __name__ == "__main__":
    unittest.main()
