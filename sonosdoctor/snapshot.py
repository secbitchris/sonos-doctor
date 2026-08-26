"""Assemble one full snapshot: discovery → probes → review → topology → UniFi."""
import socket
import time
from concurrent.futures import ThreadPoolExecutor

from . import collect, discovery, review, stp, topology, unifi


def verify_radio_derivation(devices):
    """Re-check radio-MAC derivation against every PROBED player.

    The derived map is only trustworthy while `radio = ethernet + 1` (or + 2
    for a second radio) actually holds. Wherever a probe DID return real radio
    MACs we have ground truth, so we compare against it every run rather than
    trusting a rule measured once. A future hardware generation that breaks the
    rule shows up here instead of silently mis-resolving the mesh.

    → {"checked": n, "ok": n, "violations": [...]}
    """
    checked = ok = 0
    violations = []
    for d in devices:
        mac = (d.get("mac") or "").lower()
        probed = [r.lower() for r in (d.get("radio_macs") or
                  ([d["radio_mac"]] if d.get("radio_mac") else []))]
        if not mac or not probed:
            continue
        expected = collect.radio_macs_for(mac)
        for r in probed:
            checked += 1
            if r in expected:
                ok += 1
            else:
                violations.append({"ip": d.get("ip"), "mac": mac,
                                   "radio_mac": r, "expected": expected})
    return {"checked": checked, "ok": ok, "violations": violations}


def take_snapshot(ping_count=collect.DEFAULT_PING_COUNT, discover_timeout=4.0, use_unifi=True,
                  unifi_host=None, sweep_cidr=None, force_sweep=False,
                  log=lambda msg: None):
    snap = {"generated": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "host": socket.gethostname()}

    log("SSDP discovery…")
    disc = discovery.ssdp_discover(discover_timeout)
    snap["ssdp_count"] = len(disc)
    snap["discovery_method"] = "ssdp"
    if not disc or force_sweep or sweep_cidr:
        cidr = sweep_cidr or discovery.local_subnet()
        log(f"SSDP found {len(disc)} — TCP-sweeping {cidr} for port 1400…")
        swept = discovery.tcp_sweep(cidr)
        if swept:
            snap["discovery_method"] = ("ssdp+sweep" if disc else "sweep")
            disc = {**swept, **disc}
    ips = sorted(disc)
    snap["discovered_count"] = len(ips)
    if not ips:
        snap["devices"] = []
        snap["matrix"] = []
        return snap

    log(f"{len(ips)} players — probing (ping/identity/radio/stp)…")
    with ThreadPoolExecutor(max_workers=12) as ex:
        devices = list(ex.map(
            lambda ip: collect.probe_speaker(ip, ping_count), ips))
        stp_raw = list(ex.map(stp.fetch_showstp, ips))
    for d, raw in zip(devices, stp_raw):
        if raw:
            d["stp"] = stp.parse_showstp(raw)

    alive = [d["ip"] for d in devices if d["tcp_1400_open"]]

    log("fleet review (/support/review) — one fetch covers a household…")
    by_mac = {d["mac"].lower(): d for d in devices if d.get("mac")}

    by_ip = {d["ip"]: d for d in devices if d.get("ip")}

    def merge_review(players):
        for p in players:
            d = by_mac.get((p.get("mac") or "").lower())
            # A player whose probe failed has no `mac` yet (identity is only
            # collected when port 1400 answers), so it is absent from by_mac
            # and used to be appended as a SECOND record for the same speaker.
            # Fall back to its address before creating anything.
            if d is None:
                d = by_ip.get(p.get("ip"))
            if d is None:                      # in household but not discovered
                d = {"ip": p.get("ip"), "mac": p.get("mac"),
                     "room": p.get("zone"), "tcp_1400_open": None,
                     "ssdp_missing": True, "ping": {}}
                devices.append(d)
                if d.get("ip"):
                    by_ip[d["ip"]] = d
            if p.get("mac") and not d.get("mac"):
                d["mac"] = p["mac"].lower()    # identity the probe could not get
            if d.get("mac"):
                by_mac[d["mac"].lower()] = d
            for k in ("uid", "series", "channel", "ani", "phy_errors",
                      "noise_floor", "wifi_mode", "connection_type",
                      "swgen", "household"):
                if k in p:
                    d[k] = p[k]
            if p.get("zone"):
                d["zone"] = p["zone"]          # keeps the (L)/(R) suffixes
                if not d.get("room"):
                    d["room"] = p["zone"]

    # One review covers ONE household; a LAN can hold several (S1/S2 split
    # systems, two separate setups). Keep fetching from players no review
    # has covered yet, up to 3 households.
    fleet = []
    for _ in range(3):
        uncovered = [d["ip"] for d in devices
                     if d.get("ip") in alive and d.get("tcp_1400_open")
                     and not d.get("uid")]
        if not uncovered:
            break
        got = None
        for ip in uncovered[:3]:               # retry within this household
            xml = review.fetch_review(ip)
            if xml:
                got = review.parse_review(xml)
                break
        if not got:
            break
        fleet.extend(got)
        merge_review(got)
    snap["households"] = sorted({d["household"] for d in devices
                                 if d.get("household")})

    # Mesh resolution must NOT depend on the per-speaker probe succeeding.
    # Probed radio MACs are authoritative; for every household member we also
    # derive its radio MACs from its ethernet MAC, which /support/review gives
    # us for the whole household after one GET. Without this, a speaker that
    # missed its probe vanished from the map and then reappeared in its
    # neighbours' tables as an unknown radio — i.e. reported as somebody
    # else's Sonos system.
    radio_to_mac = {}
    for d in devices:
        mac = (d.get("mac") or "").lower()
        if not mac:
            continue
        for rm in collect.radio_macs_for(mac):
            radio_to_mac.setdefault(rm, mac)
    for d in devices:                          # probed values win on conflict
        mac = (d.get("mac") or "").lower()
        if not mac:
            continue
        for rm in (d.get("radio_macs") or
                   ([d["radio_mac"]] if d.get("radio_mac") else [])):
            radio_to_mac[rm] = mac

    snap["radio_derivation"] = verify_radio_derivation(devices)
    snap["matrix"] = review.build_matrix(fleet, radio_to_mac)

    log("zone-group topology…")
    groups = []
    for ip in alive[:3]:
        soap = topology.fetch_zone_groups(ip)
        if soap:
            groups = topology.parse_zone_groups(soap)
            break
    snap["groups"] = groups
    by_uid = {d.get("uid"): d for d in devices if d.get("uid")}
    for g in groups:
        for mem in g["members"]:
            d = by_uid.get(mem.get("uuid"))
            if d is None:
                for cand in devices:
                    if cand.get("ip") and cand["ip"] == mem.get("ip"):
                        d = cand
                        break
            if d is not None:
                d["boot_seq"] = mem.get("bootseq")
                d["group"] = g["id"]
                d["is_coordinator"] = (mem.get("uuid") == g["coordinator"])
                d["role"] = mem.get("role")
                if mem.get("ethlink") is not None:
                    d["eth_link"] = mem["ethlink"]
                if mem.get("behindwifiextender") is not None:
                    d["behind_extender"] = mem["behindwifiextender"]

    uni = {"available": False, "error": "disabled"}
    if use_unifi:
        key = unifi.api_key()
        if key:
            log("UniFi enrichment…")
            uni = unifi.controller_context(key, unifi_host)
        else:
            uni = {"available": False, "error": "no API key"}
    bymac = uni.get("by_mac", {})
    for d in devices:
        mac = (d.get("mac") or "").lower().replace("-", ":")
        if mac in bymac:
            d["unifi"] = bymac[mac]
    snap["unifi"] = {k: v for k, v in uni.items() if k != "by_mac"}

    # Physical bridge points only. NOTE: UniFi's is_wired is true for EVERY
    # Sonos — the controller learns all mesh MACs on the bridging switch
    # ports — so wired-ness must come from the speaker's own view (EthLink /
    # ConnectionType). UniFi's switch+port is still the best LOCATION label,
    # and for wireless speakers it names the bridge they ride behind.
    bridges = {}
    for d in devices:
        u = d.get("unifi") or {}
        wired = d.get("eth_link") == 1 or (
            (d.get("connection_type") or "").lower().startswith(("wired", "ethernet")))
        # Boosts never join zone groups and omit ConnectionType; they are
        # wired by definition when their SSDP/HTTP side is up.
        if (d.get("model") or "").lower().find("boost") >= 0 and d.get("tcp_1400_open"):
            wired = True
        d["wired_physical"] = bool(wired)
        if wired:
            where = (f"{u['switch']} port {u.get('sw_port')}"
                     if u.get("switch") else f"wired ({d.get('room')})")
            bridges.setdefault(where, []).append(d.get("ip"))
    snap["bridge_points"] = bridges

    # Mesh tree: each speaker's actual uplink = the tunnel on its STP root
    # port. This is the "who rides whom" picture — the causal structure the
    # matrix alone can't show.
    tree = {}
    for d in devices:
        mac = (d.get("mac") or "").lower()
        s = d.get("stp") or {}
        if not mac:
            continue
        if d.get("wired_physical"):
            tree[mac] = {"parent": None, "via": "lan",
                         "path_cost": s.get("root_path_cost")}
            continue
        up = next((p for p in s.get("ports", [])
                   if p.get("index") == s.get("root_port")), None)
        if up and up.get("tunnel_to"):
            tree[mac] = {"parent": radio_to_mac.get(up["tunnel_to"],
                                                    up["tunnel_to"]),
                         "via": "sonosnet",
                         "path_cost": s.get("root_path_cost")}
    for mac, node in tree.items():             # hop depth (loop-safe walk)
        depth, seen, cur = 0, set(), mac
        while tree.get(cur, {}).get("parent") and cur not in seen:
            seen.add(cur)
            cur = tree[cur]["parent"]
            depth += 1
        node["depth"] = depth
    snap["mesh_tree"] = tree

    # playback state per group (does trouble correlate with actual audio?)
    for g in groups:
        coord = next((m for m in g["members"]
                      if m.get("uuid") == g["coordinator"]), None)
        if coord and coord.get("ip"):
            g["transport"] = topology.fetch_transport(coord["ip"])
    playing_groups = {g["id"] for g in groups if g.get("transport") == "PLAYING"}
    for d in devices:
        if d.get("group"):
            d["playing"] = d["group"] in playing_groups

    snap["devices"] = sorted(devices, key=lambda d: d.get("ip") or "")
    return snap
