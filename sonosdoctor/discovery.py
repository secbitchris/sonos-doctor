"""Discovery: SSDP first, TCP sweep of :1400 as the fallback.

On networks where multicast is filtered (common on other people's setups —
and itself the #1 cause of "the Sonos app can't find my speakers"), SSDP
returns nothing while the players are perfectly reachable. The sweep finds
them anyway, and the SSDP-vs-sweep disagreement becomes a finding.
"""
import ipaddress
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor

SSDP_ADDR, SSDP_PORT = "239.255.255.250", 1900
SONOS_PORT = 1400
ST_ZONEPLAYER = "urn:schemas-upnp-org:device:ZonePlayer:1"


def ssdp_discover(timeout=4.0, bursts=3, burst_gap=1.5):
    """M-SEARCH for Sonos ZonePlayers. Returns {ip: {response headers}}.

    🔴 BURSTS MUST BE SPACED IN TIME. The previous version sent its bursts
    back-to-back in a tight loop with no delay:

        for _ in range(bursts):        # "UDP is lossy, send twice"
            s.sendto(msg, ...)

    Two datagrams emitted microseconds apart share one instant of the network's
    state, so they are lost together. That is a DOUBLED SINGLE ATTEMPT, not a
    retry -- it defends against a corrupted packet and not at all against the
    thing that actually happens here, which is a brief multicast disruption
    (mesh reconfiguration, AP roam, IGMP snooping churn) swallowing everything
    in flight during a window.

    Measured on this fleet 2026-08-12: snapshot #25 discovered 19 of 30 players
    while all 11 "missing" ones had port 1400 open and served their ZoneName
    over HTTP the whole time. Snapshots either side found 30/30. Earlier, #7
    lost exactly 1 -- the same failure at small amplitude, which is why it was
    never noticed. Losing a third of UDP multicast responses on a wireless mesh
    is ordinary, not exceptional.

    ⭐ This is the same shape as the tcp_1400_open cascade fixed earlier today:
    ONE unreliable probe, taken once, promoted straight into a finding that
    describes a network fault that does not exist. Retries are cheap; a false
    `ssdp-missing` on 11 players is not.

    Responses are unioned across bursts (setdefault), so a player answering any
    burst counts as discovered.
    """
    msg = (
        "M-SEARCH * HTTP/1.1\r\n"
        f"HOST: {SSDP_ADDR}:{SSDP_PORT}\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 3\r\n"
        f"ST: {ST_ZONEPLAYER}\r\n\r\n"
    ).encode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    found = {}
    # Listen long enough to cover every burst plus a full MX:3 response spread
    # after the last one. Deriving this from the burst schedule keeps the two
    # from drifting apart when either is tuned.
    deadline = time.time() + max(timeout, burst_gap * (bursts - 1) + timeout)
    next_burst, sent = time.time(), 0
    try:
        while time.time() < deadline:
            now = time.time()
            if sent < bursts and now >= next_burst:
                try:
                    s.sendto(msg, (SSDP_ADDR, SSDP_PORT))
                except OSError:
                    pass                        # a failed burst is not fatal;
                                                # the remaining ones still run
                sent += 1
                next_burst = now + burst_gap
            # Never block past the deadline or past the next scheduled burst.
            slice_end = deadline if sent >= bursts else min(deadline, next_burst)
            s.settimeout(max(0.05, slice_end - time.time()))
            try:
                data, addr = s.recvfrom(2048)
            except socket.timeout:
                continue                        # 🔴 continue, NOT break: a quiet
                                                # gap between bursts is expected
                                                # and must not end the sweep
            except OSError:
                continue
            hdrs = {}
            for line in data.decode("utf-8", "ignore").split("\r\n")[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    hdrs[k.strip().upper()] = v.strip()
            found.setdefault(addr[0], hdrs)
    finally:
        s.close()
    return found


def local_subnet():
    """Best-effort /24 of the default-route interface."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 53))            # no packets actually sent (UDP)
        ip = s.getsockname()[0]
    except Exception:
        return None
    finally:
        s.close()
    return str(ipaddress.ip_network(f"{ip}/24", strict=False))


def _is_sonos(ip, timeout=2.0):
    """Port 1400 open AND the device description says Sonos."""
    try:
        with socket.create_connection((ip, 1400), timeout=timeout):
            pass
    except Exception:
        return False
    from .collect import http_get
    xml = http_get(ip, "/xml/device_description.xml", timeout=3.0)
    return bool(xml and re.search(r"Sonos|RINCON", xml))


def tcp_sweep(cidr=None, workers=64):
    """Scan a subnet for Sonos players by TCP. Returns {ip: {}}."""
    cidr = cidr or local_subnet()
    if not cidr:
        return {}
    hosts = [str(h) for h in ipaddress.ip_network(cidr, strict=False).hosts()]
    if len(hosts) > 4096:                       # refuse to sweep huge ranges
        return {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        hits = ex.map(lambda ip: ip if _is_sonos(ip) else None, hosts)
    return {ip: {} for ip in hits if ip}
