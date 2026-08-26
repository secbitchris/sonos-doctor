"""The floor distinguishes a bad link from a bad tail — and it was discarded.

Live 08-13, Pussy Palace Officiál (.140): 943 ms max in the same 10-ping burst
that reached 0.79 ms min, with 0% loss. A degraded RF link raises the floor and
drops packets; this did neither. Signal (50/50 dB), ANI (6), noise floor
(-100 dBm) and br0 drop rate (2.41%, fleet range 1.66-2.53%) all read normal
BECAUSE THEY ARE normal — the link is excellent when serviced and some packets
simply wait. The whole fleet floors at 0.70-1.31 ms; what separates .140 is the
spread: median max/min 83x against 13-19x for every peer.

`min_ms` and `max_ms` were collected by collect.ping_stats and dropped at the
storage layer, so the one number that tells those two failures apart never
reached the page. An investigation that had it would not have spent a day
ruling out link quality.
"""
import sqlite3
import unittest

from sonosdoctor import checks, store


def snap(devices, **kw):
    s = {"generated": "2026-08-13T12:00:00-0400", "host": "test",
         "discovered_count": len(devices), "devices": devices, "matrix": [],
         "mesh_tree": {}, "unifi": {"available": False}, "bridge_points": {}}
    s.update(kw)
    return s


def player(min_ms, avg_ms, max_ms, jitter_ms, loss_pct=0.0, **kw):
    d = {"ip": "192.168.1.140", "mac": "94:9f:3e:82:64:38",
         "room": "Pussy Palace", "tcp_1400_open": True, "channel": 6,
         "wifi_mode": "SONOSNET_MODE",
         "stp": {"root_prio": 0x1000, "root_mac": "28:70:4e:df:e3:7f",
                 "ports": []},
         "ping": {"min_ms": min_ms, "avg_ms": avg_ms, "max_ms": max_ms,
                  "jitter_ms": jitter_ms, "loss_pct": loss_pct}}
    d.update(kw)
    return d


def codes(devices):
    return [f["code"] for f in checks.run_checks(snap(devices))]


class TailOnlyLatency(unittest.TestCase):
    """The real .140 signature: pristine floor, huge tail, zero loss."""

    def test_clean_floor_with_a_huge_tail_is_reported_as_tail_only(self):
        # the actual 08-13T10:50 reading
        self.assertIn("tail-only-latency",
                      codes([player(0.78, 356.24, 943.0, 376.58)]))

    def test_a_raised_floor_is_NOT_tail_only(self):
        # 08-13T11:40: min 839 ms — the path itself was degraded here, and
        # calling that "just queueing" would send someone the wrong way
        self.assertNotIn("tail-only-latency",
                         codes([player(839.0, 1557.4, 2914.0, 661.44)]))

    def test_loss_means_it_is_not_merely_queueing(self):
        # buffered packets arrive late; dropped ones do not come back
        self.assertNotIn("tail-only-latency",
                         codes([player(0.8, 300.0, 900.0, 350.0, loss_pct=20.0)]))

    def test_a_healthy_speaker_is_not_flagged(self):
        # every speaker floors sub-ms; a normal 13-19x spread must stay quiet
        self.assertNotIn("tail-only-latency",
                         codes([player(0.9, 4.1, 17.2, 6.03)]))


class RebootNeedsCorroboration(unittest.TestCase):
    """BootSeq is UPnP BOOTID — bumped on re-announce, not only on reboot.

    Both live 08-13 cases were false: Boost Attic 647->648 and Boost Chris Bed
    360->361, each with uptime climbing straight through (35683 -> 36323 ->
    36913 -> 37514) and 0% loss at 0.2 ms RTT on both sides. Neither device
    ever went away, yet the finding said "rebooted 1 time(s)".
    """

    def _pair(self, b0, b1, **now):
        prev_d = {"ip": "192.168.1.186", "mac": "78:28:ca:76:3d:5a",
                  "room": "Boost Attic", "tcp_1400_open": True,
                  "boot_seq": b0, "unifi": {"uptime": 36323},
                  "ping": {"loss_pct": 0.0, "avg_ms": 0.2, "jitter_ms": 0.1,
                           "min_ms": 0.18, "max_ms": 0.3}}
        cur = dict(prev_d)
        cur["boot_seq"] = b1
        cur["unifi"] = {"uptime": now.get("uptime", 36913)}
        cur["tcp_1400_open"] = now.get("open", True)
        return snap([prev_d]), snap([cur])

    def test_bootseq_bump_with_uptime_still_climbing_is_not_a_reboot(self):
        prev, cur = self._pair(647, 648)
        found = [f["code"] for f in checks.run_checks(cur, previous=prev)]
        self.assertNotIn("reboot-detected", found)

    def test_it_is_still_reported_as_a_reannounce(self):
        prev, cur = self._pair(647, 648)
        found = [f["code"] for f in checks.run_checks(cur, previous=prev)]
        self.assertIn("bootseq-advanced", found)

    def test_bootseq_bump_with_uptime_reset_IS_a_reboot(self):
        prev, cur = self._pair(647, 648, uptime=42)
        found = [f["code"] for f in checks.run_checks(cur, previous=prev)]
        self.assertIn("reboot-detected", found)

    def test_no_uptime_available_falls_back_to_reporting_the_bump(self):
        # never claim a cause we cannot support
        prev = snap([{"ip": "192.168.1.5", "mac": "aa:bb:cc:dd:ee:01",
                      "room": "X", "tcp_1400_open": True, "boot_seq": 10,
                      "ping": {"loss_pct": 0.0, "avg_ms": 1.0, "jitter_ms": 0.5}}])
        cur = snap([{"ip": "192.168.1.5", "mac": "aa:bb:cc:dd:ee:01",
                     "room": "X", "tcp_1400_open": True, "boot_seq": 11,
                     "ping": {"loss_pct": 0.0, "avg_ms": 1.0, "jitter_ms": 0.5}}])
        found = [f["code"] for f in checks.run_checks(cur, previous=prev)]
        self.assertIn("bootseq-advanced", found)
        self.assertNotIn("reboot-detected", found)


class FloorIsStored(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(store.SCHEMA)
        self.addCleanup(self.conn.close)

    def test_min_and_max_survive_to_the_device_table(self):
        store.save_snapshot(self.conn, snap([player(0.78, 356.24, 943.0, 376.58)]))
        r = self.conn.execute(
            "SELECT min_ms, max_ms FROM device").fetchone()
        self.assertEqual((r["min_ms"], r["max_ms"]), (0.78, 943.0))

    def test_an_existing_db_without_the_columns_is_migrated(self):
        old = sqlite3.connect(":memory:")
        self.addCleanup(old.close)
        old.row_factory = sqlite3.Row
        old.executescript(store.SCHEMA.replace(
            " min_ms REAL, max_ms REAL,", " "))
        store.migrate(old)
        cols = {r["name"] for r in old.execute("PRAGMA table_info(device)")}
        self.assertIn("min_ms", cols)
        self.assertIn("max_ms", cols)


if __name__ == "__main__":
    unittest.main()
