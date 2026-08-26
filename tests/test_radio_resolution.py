"""Mesh radio-MAC resolution must not depend on a live probe.

Regression cover for the 2026-08-12 defect: `probe_speaker` collected identity
and radio MACs only when the TCP probe to port 1400 succeeded, so one dropped
SYN removed a player from the radio→ethernet map. Its neighbours still reported
its radio, which then resolved to nothing and was published as an
`unknown-mesh-neighbor` — a foreign Sonos system that was in fact our own
speaker. Snapshot #13 showed exactly this for 192.168.1.140 and 192.168.1.178.
"""
import os
import unittest

from sonosdoctor import collect, review, snapshot

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def load(name):
    with open(os.path.join(FIX, name)) as f:
        return f.read()


class TestRadioMacDerivation(unittest.TestCase):
    def test_derives_plus_one_and_plus_two(self):
        self.assertEqual(collect.radio_macs_for("94:9f:3e:82:64:38"),
                         ["94:9f:3e:82:64:39", "94:9f:3e:82:64:3a"])

    def test_carries_across_octet_boundary(self):
        self.assertEqual(collect.radio_macs_for("38:42:0b:78:f7:ff"),
                         ["38:42:0b:78:f8:00", "38:42:0b:78:f8:01"])

    def test_wraps_without_overflowing_48_bits(self):
        for r in collect.radio_macs_for("ff:ff:ff:ff:ff:ff"):
            self.assertRegex(r, r"^[0-9a-f:]{17}$")

    def test_bad_input_is_not_fatal(self):
        self.assertEqual(collect.radio_macs_for(""), [])
        self.assertEqual(collect.radio_macs_for(None), [])
        self.assertEqual(collect.radio_macs_for("not-a-mac"), [])

    def test_rule_holds_across_the_real_fleet(self):
        """The +1 rule is measured, not assumed — assert it on captured data."""
        players = review.parse_review(load("review.xml"))
        macs = {p["mac"] for p in players if p.get("mac")}
        self.assertEqual(len(macs), 30)
        # Every neighbour radio the fleet reports should resolve to a household
        # member under derivation alone, with no probe data whatsoever.
        derived = {}
        for m in macs:
            for r in collect.radio_macs_for(m):
                derived.setdefault(r, m)
        heard = {n["radio_mac"] for p in players for n in p["neighbours"]}
        unresolved = sorted(heard - set(derived))
        self.assertEqual(
            unresolved, ["48:a6:b8:e7:43:77"],
            "derivation should resolve every household radio; the single "
            "expected leftover is the genuinely unknown neighbour")


class TestVerifyRadioDerivation(unittest.TestCase):
    def test_probed_values_that_match_are_clean(self):
        devices = [{"ip": "192.168.1.143", "mac": "94:9f:3e:fe:a3:92",
                    "radio_macs": ["94:9f:3e:fe:a3:93"]}]
        r = snapshot.verify_radio_derivation(devices)
        self.assertEqual((r["checked"], r["ok"], r["violations"]), (1, 1, []))

    def test_second_radio_at_plus_two_is_accepted(self):
        devices = [{"ip": "192.168.1.120", "mac": "34:7e:5c:9a:07:cd",
                    "radio_macs": ["34:7e:5c:9a:07:ce", "34:7e:5c:9a:07:cf"]}]
        r = snapshot.verify_radio_derivation(devices)
        self.assertEqual(r["ok"], 2)
        self.assertEqual(r["violations"], [])

    def test_a_broken_rule_is_reported_not_swallowed(self):
        devices = [{"ip": "192.168.1.99", "mac": "aa:bb:cc:dd:ee:00",
                    "radio_macs": ["aa:bb:cc:dd:ee:77"]}]
        r = snapshot.verify_radio_derivation(devices)
        self.assertEqual(len(r["violations"]), 1)
        self.assertEqual(r["violations"][0]["radio_mac"], "aa:bb:cc:dd:ee:77")

    def test_unprobed_players_are_not_counted_as_evidence(self):
        """A derived-only player proves nothing; it must not inflate `ok`."""
        devices = [{"ip": "192.168.1.140", "mac": "94:9f:3e:82:64:38"}]
        r = snapshot.verify_radio_derivation(devices)
        self.assertEqual((r["checked"], r["ok"]), (0, 0))


class TestUnreachablePlayerIsNotForeign(unittest.TestCase):
    """The actual snapshot-#13 scenario, end to end through build_matrix."""

    def setUp(self):
        self.players = review.parse_review(load("review.xml"))
        # Simulate the failed probe: .140 and .178 contribute no radio data.
        self.dark = {"94:9f:3e:82:64:38", "94:9f:3e:ff:ce:1c"}

    def _resolve(self, use_derivation):
        radio_to_mac = {}
        if use_derivation:
            for p in self.players:
                for r in collect.radio_macs_for(p["mac"]):
                    radio_to_mac.setdefault(r, p["mac"])
        for p in self.players:                     # probed data, minus the dark
            if p["mac"] not in self.dark:
                for r in collect.radio_macs_for(p["mac"])[:1]:
                    radio_to_mac[r] = p["mac"]
        return review.build_matrix(self.players, radio_to_mac)

    def test_without_derivation_own_radios_look_foreign(self):
        edges = self._resolve(use_derivation=False)
        unresolved = {e["dst_mac"] for e in edges if not e["dst_resolved"]}
        self.assertIn("94:9f:3e:82:64:39", unresolved)
        self.assertIn("94:9f:3e:ff:ce:1d", unresolved)

    def test_with_derivation_they_resolve_to_themselves(self):
        edges = self._resolve(use_derivation=True)
        by_dst = {e["dst_mac"]: e for e in edges}
        self.assertTrue(by_dst["94:9f:3e:82:64:38"]["dst_resolved"])
        self.assertTrue(by_dst["94:9f:3e:ff:ce:1c"]["dst_resolved"])
        unresolved = {e["dst_mac"] for e in edges if not e["dst_resolved"]}
        self.assertEqual(unresolved, {"48:a6:b8:e7:43:77"},
                         "only the genuinely unknown radio should remain")


if __name__ == "__main__":
    unittest.main()
