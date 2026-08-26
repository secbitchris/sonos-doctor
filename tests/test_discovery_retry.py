"""SSDP discovery must survive a transient multicast loss.

Regression cover for the 2026-08-12 defect: `ssdp_discover` sent its bursts
back-to-back in a tight loop, so both datagrams shared one instant of network
state and were lost together. Snapshot #25 then discovered 19 of 30 players and
raised 11 `ssdp-missing` warnings, while every one of those 11 had port 1400
open and served its ZoneName over HTTP throughout. Snapshots either side found
30/30. Snapshot #7 lost exactly 1 — the same failure at small amplitude.

These tests use a fake socket so they assert the SCHEDULE and the LOOP CONTROL,
which is where the bug lived, rather than depending on a live mesh.
"""
import unittest

from sonosdoctor import discovery


class FakeSocket:
    """Records send times and replays scripted responses on a virtual clock."""

    def __init__(self, clock, script, quiet_periods=0):
        # script: {burst_index_after_which_to_answer: [ip, ...]}
        # quiet_periods: how many timeouts to serve BEFORE releasing anything,
        #                modelling responses that arrive after a lull. This is
        #                what separates `continue` from `break` in the loop.
        self.clock = clock
        self.script = script
        self.quiet_left = quiet_periods
        self.sends = []           # virtual timestamps of each sendto
        self.timeout = None
        self.pending = []
        self.closed = False

    def setsockopt(self, *a):
        pass

    def settimeout(self, t):
        self.timeout = t

    def sendto(self, msg, addr):
        self.sends.append(self.clock.now)
        for ip in self.script.get(len(self.sends), []):
            self.pending.append(ip)

    def recvfrom(self, n):
        if self.quiet_left > 0:
            self.quiet_left -= 1
            self.clock.now += max(self.timeout or 0.05, 0.05)
            raise __import__("socket").timeout()
        if not self.pending:
            # Nothing queued: consume the whole timeout slice, then report the
            # quiet period exactly as a real socket does.
            self.clock.now += max(self.timeout or 0.05, 0.05)
            raise __import__("socket").timeout()
        ip = self.pending.pop(0)
        self.clock.now += 0.01
        return (b"HTTP/1.1 200 OK\r\nST: urn:x\r\nUSN: uuid:RINCON_%s\r\n\r\n"
                % ip.encode()), (ip, 1900)

    def close(self):
        self.closed = True


class Clock:
    def __init__(self):
        self.now = 1000.0


def run_with(script, quiet_periods=0, **kw):
    clock = Clock()
    fake = FakeSocket(clock, script, quiet_periods)
    real_socket, real_time = discovery.socket.socket, discovery.time.time
    discovery.socket.socket = lambda *a, **k: fake
    discovery.time.time = lambda: clock.now
    try:
        return discovery.ssdp_discover(**kw), fake
    finally:
        discovery.socket.socket = real_socket
        discovery.time.time = real_time


class TestBurstsAreSpaced(unittest.TestCase):
    def test_bursts_are_separated_in_time(self):
        """The whole point: two sends microseconds apart are not a retry."""
        _, fake = run_with({}, timeout=4.0, bursts=3, burst_gap=1.5)
        self.assertEqual(len(fake.sends), 3)
        gaps = [b - a for a, b in zip(fake.sends, fake.sends[1:])]
        for g in gaps:
            self.assertGreaterEqual(
                g, 1.4, f"bursts only {g:.3f}s apart — that is the original bug")

    def test_socket_is_closed(self):
        _, fake = run_with({}, timeout=1.0, bursts=2, burst_gap=0.5)
        self.assertTrue(fake.closed)


class TestTransientLossIsSurvived(unittest.TestCase):
    def test_a_player_answering_only_the_last_burst_is_found(self):
        """The regression. The old code `break`s on the first quiet gap, so a
        response arriving after burst 3 was never collected."""
        found, fake = run_with({3: ["192.168.1.140"]},
                               timeout=4.0, bursts=3, burst_gap=1.5)
        self.assertIn("192.168.1.140", found)
        self.assertEqual(len(fake.sends), 3)

    def test_a_quiet_gap_does_not_end_the_sweep(self):
        """Burst 1 answers, burst 2 is silent, burst 3 answers again."""
        found, _ = run_with({1: ["192.168.1.143"], 3: ["192.168.1.178"]},
                            timeout=4.0, bursts=3, burst_gap=1.5)
        self.assertEqual(sorted(found), ["192.168.1.143", "192.168.1.178"])

    def test_responses_are_unioned_not_replaced(self):
        found, _ = run_with({1: ["192.168.1.1", "192.168.1.2"],
                             2: ["192.168.1.2", "192.168.1.3"]},
                            timeout=3.0, bursts=2, burst_gap=1.0)
        self.assertEqual(sorted(found), ["192.168.1.1", "192.168.1.2", "192.168.1.3"])

    def test_a_response_after_a_lull_is_still_collected(self):
        """Pins `continue` rather than `break` in the recv loop.

        With bursts now SPACED, a quiet period between them is the normal case,
        not the end of the sweep. The original loop did `break` on the first
        socket.timeout, which — once bursts are spread over seconds — would end
        discovery before the later bursts could ever be answered.
        """
        found, _ = run_with({1: ["192.168.1.151"]}, quiet_periods=2,
                            timeout=4.0, bursts=3, burst_gap=1.5)
        self.assertIn("192.168.1.151", found,
                      "a response arriving after a lull was dropped — the recv "
                      "loop is breaking on the first timeout again")

    def test_total_silence_returns_empty_not_an_error(self):
        """A genuinely dead network must still return cleanly — an exception
        here would abort the whole snapshot, not just discovery."""
        found, _ = run_with({}, timeout=2.0, bursts=2, burst_gap=1.0)
        self.assertEqual(found, {})


class TestListenWindowCoversTheSchedule(unittest.TestCase):
    def test_window_extends_past_the_final_burst(self):
        """A listen window shorter than the burst schedule would send bursts it
        can never hear the answers to."""
        _, fake = run_with({}, timeout=4.0, bursts=4, burst_gap=1.5)
        self.assertEqual(len(fake.sends), 4,
                         "every scheduled burst must actually be sent")


if __name__ == "__main__":
    unittest.main()
