"""Two storage-layer facts the live DB forced.

1. `snapshot.raw` was 33.3 MB of a 41.6 MB database after ONE day (247 KB per
   snapshot, every 10 minutes). At the 21-day retention cron already runs that
   projects to ~806 MB on a CT113 root filesystem of 3.9 GB with 2.9 GB free.
   It fits today and leaves no room to raise the cadence or grow the fleet.

2. A finding present in 100% of recent snapshots and one present in 10% render
   identically. Live 08-13: `high-ani` on The Mula Room (.218) was present in
   40 of 40 snapshots while `high-ani` on The Mula Room (.124) was present in
   4 — a standing condition and a passing blip, shown the same way.
"""
import json
import sqlite3
import unittest

from sonosdoctor import store


def snap(ts, devices=(), **kw):
    s = {"generated": ts, "host": "test", "discovered_count": len(devices),
         "devices": list(devices), "matrix": [], "mesh_tree": {},
         "unifi": {"available": False}, "bridge_points": {}}
    s.update(kw)
    return s


class DbCase(unittest.TestCase):
    def mem_db(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(store.SCHEMA)
        self.addCleanup(conn.close)
        return conn


class RawCompression(DbCase):
    def test_snapshot_round_trips_unchanged(self):
        conn = self.mem_db()
        original = snap("2026-08-13T12:00:00-0400",
                        devices=[{"ip": "192.168.1.5", "mac": "aa:bb:cc:dd:ee:ff",
                                  "room": "Kitchen", "ping": {"avg_ms": 2.0}}],
                        note="unicode ok ♪ Officiál")
        store.save_snapshot(conn, original)
        got = store.get_snapshot(conn)
        for k, v in original.items():
            self.assertEqual(got[k], v, f"key {k} did not survive the round trip")

    def test_raw_is_stored_smaller_than_the_json(self):
        conn = self.mem_db()
        # realistic shape: repetitive device dicts compress well
        devices = [{"ip": f"192.168.1.{i}", "mac": f"aa:bb:cc:dd:ee:{i:02x}",
                    "room": f"Room {i}", "wifi_mode": "SONOSNET_MODE",
                    "ping": {"loss_pct": 0.0, "avg_ms": 2.0, "jitter_ms": 1.0}}
                   for i in range(30)]
        s = snap("2026-08-13T12:00:00-0400", devices=devices)
        store.save_snapshot(conn, s)
        stored = conn.execute("SELECT raw FROM snapshot").fetchone()["raw"]
        self.assertLess(len(stored), len(json.dumps(s)) // 2,
                        "compression should at least halve a realistic payload")

    def test_legacy_plaintext_rows_still_read(self):
        # rows written before compression must not become unreadable
        conn = self.mem_db()
        s = snap("2026-08-13T11:00:00-0400")
        conn.execute("INSERT INTO snapshot(ts, host, discovered,"
                     " unifi_available, source, raw) VALUES(?,?,?,?,?,?)",
                     (s["generated"], "test", 0, 0, "sonos-doctor",
                      json.dumps(s)))
        got = store.get_snapshot(conn)
        self.assertEqual(got["generated"], s["generated"])
        self.assertEqual(got["host"], "test")

    def test_previous_snapshot_also_reads_compressed_rows(self):
        conn = self.mem_db()
        store.save_snapshot(conn, snap("2026-08-13T10:00:00-0400"))
        store.save_snapshot(conn, snap("2026-08-13T10:10:00-0400"))
        prev = store.previous_snapshot(conn, "2026-08-13T10:10:00-0400")
        self.assertEqual(prev["generated"], "2026-08-13T10:00:00-0400")


class FindingPersistence(DbCase):
    """How often has this exact finding been present recently?"""

    def _fleet(self, conn, present_in):
        """10 snapshots; the finding is present in the given 0-based indexes."""
        for i in range(10):
            f = [{"severity": "warn", "code": "high-ani",
                  "subject": "The Mula Room (192.168.1.218)",
                  "message": "x"}] if i in present_in else []
            store.save_snapshot(conn, snap(f"2026-08-13T1{i}:00:00-0400"), f)

    def test_finding_in_every_snapshot_is_100_percent(self):
        conn = self.mem_db()
        self._fleet(conn, range(10))
        p = store.finding_persistence(conn, window=10)
        self.assertEqual(p[("high-ani", "The Mula Room (192.168.1.218)")], 100)

    def test_finding_in_one_of_ten_is_10_percent(self):
        conn = self.mem_db()
        self._fleet(conn, {3})
        p = store.finding_persistence(conn, window=10)
        self.assertEqual(p[("high-ani", "The Mula Room (192.168.1.218)")], 10)

    def test_window_excludes_older_snapshots(self):
        conn = self.mem_db()
        self._fleet(conn, {0, 1})          # only the two OLDEST have it
        p = store.finding_persistence(conn, window=5)
        self.assertEqual(p.get(("high-ani", "The Mula Room (192.168.1.218)"), 0), 0)

    def test_absent_finding_is_not_reported(self):
        conn = self.mem_db()
        self._fleet(conn, [])
        self.assertEqual(store.finding_persistence(conn, window=10), {})

    def test_served_findings_carry_their_persistence(self):
        # the page reads findings from get_snapshot; the rate has to ride along
        conn = self.mem_db()
        self._fleet(conn, range(10))
        chronic = store.get_snapshot(conn)["_findings"][0]
        self.assertEqual(chronic["persistence"], 100)

    def test_a_first_time_finding_reads_low_not_absent(self):
        conn = self.mem_db()
        self._fleet(conn, {9})            # present only in the newest snapshot
        f = store.get_snapshot(conn)["_findings"][0]
        self.assertEqual(f["persistence"], 10)


if __name__ == "__main__":
    unittest.main()
