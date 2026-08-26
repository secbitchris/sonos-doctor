"""Per-speaker probes: port 1400, device description, ping, radio MAC."""
import html
import re
import socket
import statistics
import subprocess
import sys
import time
import urllib.request

SONOS_PORT = 1400


def http_get(ip, path, timeout=8.0):
    """GET http://ip:1400/<path> → text, or None on failure."""
    try:
        req = urllib.request.Request(f"http://{ip}:{SONOS_PORT}{path}")
        with urllib.request.urlopen(req, timeout=timeout) as f:
            return f.read().decode("utf-8", "ignore")
    except Exception:
        return None


def tcp_check(ip, port=SONOS_PORT, timeout=2.0, attempts=3, backoff=0.4):
    """→ (open, connect_ms). Retries before reporting closed.

    A single dropped SYN on a busy mesh used to be enough to declare a healthy
    speaker down, which raised a `port-1400-closed` CRITICAL and — because the
    probe also gated identity collection — made the speaker's own radio show up
    as a foreign system. Only a run of failures is evidence of a closed port.
    """
    for i in range(attempts):
        t0 = time.time()
        try:
            with socket.create_connection((ip, port), timeout=timeout):
                return True, round((time.time() - t0) * 1000, 1)
        except Exception:
            if i + 1 < attempts:
                time.sleep(backoff * (i + 1))
    return False, None


def radio_macs_for(eth_mac):
    """Derive a Sonos unit's radio MACs from its ethernet MAC.

    A Sonos player's radio MAC is its ethernet MAC + 1, and a unit with a
    second (5 GHz) radio uses + 2. Verified across the full 30-player fleet
    and 8 distinct OUIs: +1 held for 30/30, and both dual-radio units matched
    +2 for their second radio.

    This exists so mesh resolution does NOT depend on a live per-speaker probe.
    The household roster from /support/review carries every player's ethernet
    MAC after a single GET to any one reachable speaker, so a player that is
    momentarily unreachable can still be recognised in its neighbours' tables
    instead of being reported as somebody else's equipment.

    Trade-off, stated plainly: +2 could in principle collide with a genuinely
    foreign unit bought in the same MAC block as ours. That would cost one
    suppressed info-level finding. The failure it replaces cost a false
    "foreign Sonos system" claim about our own speaker, which is worse.
    `verify_radio_derivation` re-checks the rule on every probed player so a
    future hardware generation that breaks it is reported, not silently trusted.
    """
    try:
        base = int(eth_mac.replace(":", ""), 16)
    except (ValueError, AttributeError):
        return []
    out = []
    for delta in (1, 2):
        h = "%012x" % ((base + delta) & 0xFFFFFFFFFFFF)
        out.append(":".join(h[i:i + 2] for i in range(0, 12, 2)))
    return out


def device_info(ip, timeout=3.0):
    """Parse /xml/device_description.xml — model, room, serial, MAC."""
    out = {}
    xml = http_get(ip, "/xml/device_description.xml", timeout)
    if xml is None:
        return {"error": "device_description unreachable"}
    for tag, key in (("roomName", "room"), ("modelName", "model"),
                     ("modelNumber", "model_number"), ("displayName", "display"),
                     ("serialNum", "serial"), ("MACAddress", "mac"),
                     ("softwareVersion", "sw"), ("hardwareVersion", "hw")):
        m = re.search(rf"<{tag}>(.*?)</{tag}>", xml)
        if m:
            out[key] = html.unescape(m.group(1))
    return out


def radio_macs(ip, timeout=5.0):
    """ALL wireless MACs from /status/ifconfig (ath*/wlan* interfaces).

    The mesh matrix identifies neighbours by RADIO MACs, which differ from
    the ethernet MAC in device_description.xml — and home-theater satellites
    use a second (5 GHz) radio with its own MAC, so one is not enough.
    """
    txt = http_get(ip, "/status/ifconfig", timeout)
    if not txt:
        return []
    return [m.lower() for m in re.findall(
        r"(?:ath|wlan)\d\S*\s+Link encap.*?HWaddr\s+([0-9A-Fa-f:]{17})",
        txt, re.S)]


def battery_status(ip, timeout=4.0):
    """Roam/Move battery from /status/batterystatus (absent on mains models).

    Real format (verified against SoCo's parser of actual hardware):
    <LocalBatteryStatus><Data name="Level">100</Data>
    <Data name="PowerSource">SONOS_CHARGING_RING</Data>...
    """
    txt = http_get(ip, "/status/batterystatus", timeout)
    if not txt:
        return None
    return parse_battery(txt)


def parse_battery(txt):
    pairs = dict(re.findall(r'<Data name="([^"]+)"[^>]*>([^<]*)</Data>', txt))
    if not pairs:                              # fallback: plain-tag variant
        for tag in ("Level", "Health", "PowerSource", "Temperature"):
            m = re.search(rf"<{tag}>([^<]+)</{tag}>", txt, re.I)
            if m:
                pairs[tag] = m.group(1)
    out = {}
    for src, key in (("Level", "level"), ("Health", "health"),
                     ("PowerSource", "power_source"), ("Temperature", "temp")):
        if src in pairs:
            out[key] = pairs[src]
    if "level" in out:
        try:
            out["level"] = int(re.sub(r"\D", "", out["level"]))
        except ValueError:
            pass
    return out or None


DEFAULT_PING_COUNT = 30
"""Packets per probe.

At 10, ONE lost packet was 10% loss and TWO were 20% — the crit threshold. A
critical resting on two ICMP packets is a coin flip, and it produced 7 crits
in 20 snapshots. Raised to 30 so the SAME threshold needs six packets, which
is a signal. Resolution, not a looser threshold: loosening loss_crit_pct would
have hidden real loss instead of measuring it properly.

Costs wall-clock only. MEASURED, not estimated: a 30-player snapshot went from
~16 s to 34.8 s. The pool is max_workers=12, so 30 speakers ping in 3 batches
and the +5 s per batch is paid three times — my first estimate of "~5 s" was
wrong for exactly that reason. 34.8 s against a 600 s cron is a 5.8% duty
cycle, which is fine; widening the pool to >=30 would bring it back near 20 s
if that ever matters. It also triples the samples behind min/max, which
sharpens the tail-only-latency signature rather than blunting it.
"""


def ping_stats(ip, count=DEFAULT_PING_COUNT):
    """Latency / jitter / loss. Jitter = stdev of RTTs.

    Tries a 0.25 s interval; if the OS restricts sub-second intervals to
    root (macOS does), falls back to the default 1 s interval.
    """
    for args in (["-i", "0.25"], []):
        try:
            r = subprocess.run(
                ["ping", "-n", "-c", str(count)] + args + [ip],
                capture_output=True, text=True, timeout=count * 1.5 + 15)
        except Exception as e:
            return {"error": str(e)[:80]}
        rtts = [float(x) for x in re.findall(r"time=([\d.]+)", r.stdout)]
        if not rtts and args and ("privilege" in r.stderr.lower()
                                  or "permission" in r.stderr.lower()
                                  or "interval" in r.stderr.lower()):
            continue                             # retry at default interval
        lost = count - len(rtts)
        return {
            "sent": count, "received": len(rtts),
            "loss_pct": round(100.0 * lost / count, 1),
            "min_ms": round(min(rtts), 2) if rtts else None,
            "avg_ms": round(statistics.fmean(rtts), 2) if rtts else None,
            "max_ms": round(max(rtts), 2) if rtts else None,
            "jitter_ms": round(statistics.stdev(rtts), 2) if len(rtts) > 1 else 0.0,
        }
    return {"error": "ping failed"}


def probe_speaker(ip, ping_count=DEFAULT_PING_COUNT):
    """Full per-speaker probe. Returns a device dict."""
    ok, ms = tcp_check(ip)
    d = {"ip": ip, "tcp_1400_open": ok, "tcp_connect_ms": ms}
    if ok:
        d.update(device_info(ip))
        rms = radio_macs(ip)
        if rms:
            d["radio_mac"] = rms[0]
            d["radio_macs"] = rms
        if any(w in (d.get("model") or "").lower() for w in ("roam", "move")):
            b = battery_status(ip)
            if b:
                d["battery"] = b
    d["ping"] = ping_stats(ip, ping_count)
    return d
