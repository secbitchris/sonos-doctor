"""A finding seen once renders provisional; it confirms on the second sighting.

Operator decision 2026-08-12. Every misleading finding this fleet produced in a
day came from a single unretried probe in a single snapshot, with clean
snapshots either side (#13: 3 false criticals; #25: 11 false warnings). Chosen
over "require 2 snapshots before warning" so a genuine problem stays visible
immediately and the page states confidence instead of delaying the alert.
"""
import os
import tempfile
import unittest

from sonosdoctor import store


def snap(ts, gen):
    return {"generated": gen, "host": "t", "devices": [], "matrix": []}


class ProvisionalBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "h.db")
        self.conn = store.open_db(self.db)
        self.addCleanup(self.conn.close)

    def add(self, gen, findings):
        store.save_snapshot(self.conn, snap(gen, gen), findings)

    def latest_findings(self):
        return {(f["code"], f["subject"]): f
                for f in store.get_snapshot(self.conn)["_findings"]}


F_A = {"severity": "crit", "code": "packet-loss", "subject": "living-room",
       "message": "40% packet loss."}
F_B = {"severity": "warn", "code": "high-ani", "subject": "studio5",
       "message": "ANI 9."}


class TestProvisionalMarking(ProvisionalBase):
    def test_first_ever_snapshot_is_not_annotated(self):
        """No previous snapshot means UNKNOWN, not provisional.

        Marking everything provisional with no history is a claim we cannot
        support, and it understates a real critical at exactly the moment there
        is no history to reassure anyone.
        """
        self.add("2026-08-12T10:00:00-0400", [dict(F_A)])
        f = self.latest_findings()[("packet-loss", "living-room")]
        self.assertNotIn("provisional", f)

    def test_a_new_finding_is_provisional(self):
        self.add("2026-08-12T10:00:00-0400", [])
        self.add("2026-08-12T10:10:00-0400", [dict(F_A)])
        self.assertTrue(self.latest_findings()[("packet-loss", "living-room")]
                        ["provisional"])

    def test_it_confirms_on_the_second_consecutive_sighting(self):
        self.add("2026-08-12T10:00:00-0400", [])
        self.add("2026-08-12T10:10:00-0400", [dict(F_A)])
        self.add("2026-08-12T10:20:00-0400", [dict(F_A)])
        self.assertFalse(self.latest_findings()[("packet-loss", "living-room")]
                         ["provisional"])

    def test_it_goes_provisional_again_after_a_gap(self):
        """The #13/#25 shape exactly: present, absent, present. The reappearance
        is a fresh single sighting and must not inherit the old confirmation."""
        self.add("2026-08-12T10:00:00-0400", [dict(F_A)])
        self.add("2026-08-12T10:10:00-0400", [dict(F_A)])
        self.add("2026-08-12T10:20:00-0400", [])
        self.add("2026-08-12T10:30:00-0400", [dict(F_A)])
        self.assertTrue(self.latest_findings()[("packet-loss", "living-room")]
                        ["provisional"])

    def test_findings_are_judged_independently(self):
        self.add("2026-08-12T10:00:00-0400", [dict(F_A)])
        self.add("2026-08-12T10:10:00-0400", [dict(F_A), dict(F_B)])
        got = self.latest_findings()
        self.assertFalse(got[("packet-loss", "living-room")]["provisional"])
        self.assertTrue(got[("high-ani", "studio5")]["provisional"])

    def test_a_drifting_message_still_confirms(self):
        """Keyed on (code, subject) only. A jitter or dB reading that moves
        between sweeps is the SAME ongoing condition, not a new finding — if the
        message were part of the key, a fluctuating measurement could never
        confirm and would sit provisional forever."""
        a1 = dict(F_A, message="41% packet loss.")
        a2 = dict(F_A, message="38% packet loss.")
        self.add("2026-08-12T10:00:00-0400", [a1])
        self.add("2026-08-12T10:10:00-0400", [a2])
        self.assertFalse(self.latest_findings()[("packet-loss", "living-room")]
                         ["provisional"])

    def test_severity_change_still_confirms(self):
        """Same condition escalating warn -> crit is still the same condition."""
        self.add("2026-08-12T10:00:00-0400", [dict(F_A, severity="warn")])
        self.add("2026-08-12T10:10:00-0400", [dict(F_A, severity="crit")])
        got = self.latest_findings()[("packet-loss", "living-room")]
        self.assertFalse(got["provisional"])
        self.assertEqual(got["severity"], "crit")


if __name__ == "__main__":
    unittest.main()
