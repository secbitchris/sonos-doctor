"""SQLite history. Full snapshots as JSON blobs + flat tables for trends."""
import json
import zlib
import os
import sqlite3

DEFAULT_DB = os.path.expanduser("~/.sonos-doctor/history.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshot(
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    host TEXT,
    discovered INTEGER,
    unifi_available INTEGER,
    source TEXT DEFAULT 'sonos-doctor',
    raw TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS device(
    snapshot_id INTEGER REFERENCES snapshot(id) ON DELETE CASCADE,
    mac TEXT, radio_mac TEXT, ip TEXT, room TEXT, model_number TEXT, sw TEXT,
    channel INTEGER, ani INTEGER, phy_errors INTEGER, noise_floor INTEGER,
    wired INTEGER, tcp_1400_open INTEGER, loss_pct REAL, avg_ms REAL,
    jitter_ms REAL, min_ms REAL, max_ms REAL,
    boot_seq INTEGER, signal INTEGER, satisfaction INTEGER,
    uptime INTEGER, switch TEXT, sw_port INTEGER, ap TEXT);
CREATE INDEX IF NOT EXISTS idx_device_mac ON device(mac, snapshot_id);
CREATE TABLE IF NOT EXISTS edge(
    snapshot_id INTEGER REFERENCES snapshot(id) ON DELETE CASCADE,
    src_mac TEXT, dst_mac TEXT, from_db INTEGER, to_db INTEGER,
    stp INTEGER, dst_resolved INTEGER);
CREATE TABLE IF NOT EXISTS finding(
    snapshot_id INTEGER REFERENCES snapshot(id) ON DELETE CASCADE,
    severity TEXT, code TEXT, subject TEXT, message TEXT);
"""


def open_db(path=None):
    path = path or DEFAULT_DB
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")   # cron writer + web reader coexist
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


DEVICE_COLS = (
    "snapshot_id", "mac", "radio_mac", "ip", "room", "model_number", "sw",
    "channel", "ani", "phy_errors", "noise_floor", "wired", "tcp_1400_open",
    "loss_pct", "avg_ms", "jitter_ms", "min_ms", "max_ms", "boot_seq",
    "signal", "satisfaction", "uptime", "switch", "sw_port", "ap")


def migrate(conn):
    """Add columns an older database predates. ALTER TABLE only appends, so
    the INSERT names its columns rather than relying on their order."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(device)")}
    for col, decl in (("min_ms", "REAL"), ("max_ms", "REAL")):
        if col not in have:
            conn.execute(f"ALTER TABLE device ADD COLUMN {col} {decl}")
    conn.commit()


def _device_row(sid, d):
    p = d.get("ping") or {}
    u = d.get("unifi") or {}
    # NEVER UniFi's is_wired here — the controller marks every Sonos wired
    # (mesh MACs learned on bridge ports); only speaker-side truth is stored
    wired = d.get("wired_physical")
    if wired is None:
        ct = (d.get("connection_type") or "").lower()
        wired = d.get("eth_link") == 1 or ct.startswith(("wired", "ethernet")) or None
    return (sid, (d.get("mac") or "").lower() or None, d.get("radio_mac"),
            d.get("ip"), d.get("room"), d.get("model_number"), d.get("sw"),
            d.get("channel"), d.get("ani"), d.get("phy_errors"),
            d.get("noise_floor"),
            None if wired is None else int(bool(wired)),
            None if d.get("tcp_1400_open") is None else int(d["tcp_1400_open"]),
            p.get("loss_pct"), p.get("avg_ms"), p.get("jitter_ms"),
            p.get("min_ms"), p.get("max_ms"),
            d.get("boot_seq"), u.get("signal"), u.get("satisfaction"),
            u.get("uptime"), u.get("switch"), u.get("sw_port"), u.get("ap"))


def _pack(snap):
    """Compress the raw snapshot JSON.

    Live 08-13: raw was 33.3 MB of a 41.6 MB database after ONE day — 247 KB
    per snapshot every 10 minutes, ~806 MB projected at the 21-day retention
    cron already runs, on a 3.9 GB root. The payload is highly repetitive
    (30 near-identical device dicts), so zlib takes roughly an order of
    magnitude off and buys back the headroom to raise cadence or grow the fleet.
    """
    return zlib.compress(json.dumps(snap).encode(), 6)


def _unpack(raw):
    """Read a raw column written either compressed (BLOB) or plain (legacy TEXT)."""
    if isinstance(raw, (bytes, bytearray)):
        try:
            return json.loads(zlib.decompress(raw))
        except zlib.error:
            return json.loads(bytes(raw).decode())
    return json.loads(raw)


def save_snapshot(conn, snap, findings=(), source="sonos-doctor"):
    cur = conn.execute(
        "INSERT INTO snapshot(ts, host, discovered, unifi_available, source, raw)"
        " VALUES(?,?,?,?,?,?)",
        (snap.get("generated"), snap.get("host"), snap.get("discovered_count"),
         int(bool((snap.get("unifi") or {}).get("available"))), source,
         _pack(snap)))
    sid = cur.lastrowid
    conn.executemany(
        "INSERT INTO device(" + ",".join(DEVICE_COLS) + ") VALUES("
        + ",".join("?" * len(DEVICE_COLS)) + ")",
        [_device_row(sid, d) for d in snap.get("devices", [])])
    conn.executemany(
        "INSERT INTO edge VALUES(?,?,?,?,?,?,?)",
        [(sid, e["src_mac"], e["dst_mac"], e["from_db"], e["to_db"],
          e.get("stp"), int(bool(e.get("dst_resolved"))))
         for e in snap.get("matrix", [])])
    conn.executemany(
        "INSERT INTO finding VALUES(?,?,?,?,?)",
        [(sid, f["severity"], f["code"], f["subject"], f["message"])
         for f in findings])
    conn.commit()
    return sid


def list_snapshots(conn, limit=100):
    return [dict(r) for r in conn.execute(
        "SELECT id, ts, host, discovered, unifi_available, source,"
        " (SELECT COUNT(*) FROM finding f WHERE f.snapshot_id = s.id"
        "   AND severity='crit') AS crits,"
        " (SELECT COUNT(*) FROM finding f WHERE f.snapshot_id = s.id"
        "   AND severity='warn') AS warns"
        " FROM snapshot s ORDER BY ts DESC LIMIT ?", (limit,))]


def _mark_provisional(conn, sid, findings):
    """Flag findings not present in the immediately preceding snapshot.

    WHY (2026-08-12, operator decision). Every misleading finding this fleet
    produced in one day came from a single unretried probe in a single snapshot,
    with clean snapshots either side:

        #13   3 criticals   one failed port-1400 probe   -> all false
        #25  11 warnings    one lossy SSDP sweep         -> all false

    The retries that fix those defects are in; this is the safety net for the
    next unreliable probe nobody has found yet.

    ⭐ PROVISIONAL, NOT SUPPRESSED, and chosen over "require 2 snapshots before
    warning" deliberately: a genuine outage stays visible the instant it is
    seen, and the page states how much confidence to place in it rather than
    delaying it by a collection interval. Suppression trades a real alert for a
    quiet dashboard; annotation does not.

    A finding is keyed by (code, subject) — severity and message are excluded so
    a finding that persists while its measured value drifts (a jitter figure, a
    dB reading) still counts as the same ongoing condition and confirms.

    🔴 NO PREVIOUS SNAPSHOT MEANS UNKNOWN, NOT PROVISIONAL. On the very first
    snapshot, or when history has been pruned, we have not checked anything, so
    nothing is annotated. Marking everything provisional there would be a claim
    we cannot support, and it would understate a real critical at exactly the
    moment there is no history to reassure anyone.
    """
    row = conn.execute(
        "SELECT id FROM snapshot WHERE id < ? ORDER BY id DESC LIMIT 1",
        (sid,)).fetchone()
    if not row:
        return findings
    prev = {(r["code"], r["subject"]) for r in conn.execute(
        "SELECT code, subject FROM finding WHERE snapshot_id=?", (row["id"],))}
    for f in findings:
        f["provisional"] = (f["code"], f["subject"]) not in prev
    return findings


def get_snapshot(conn, sid=None):
    """Full snapshot dict (raw JSON) + its findings. Latest if sid is None."""
    q = "SELECT * FROM snapshot"
    row = conn.execute(
        q + (" WHERE id=?" if sid else " ORDER BY ts DESC LIMIT 1"),
        (sid,) if sid else ()).fetchone()
    if not row:
        return None
    snap = _unpack(row["raw"])
    snap["_id"], snap["_source"] = row["id"], row["source"]
    findings = _mark_provisional(conn, row["id"], [dict(r) for r in conn.execute(
        "SELECT severity, code, subject, message FROM finding"
        " WHERE snapshot_id=? ORDER BY CASE severity WHEN 'crit' THEN 0"
        " WHEN 'warn' THEN 1 ELSE 2 END", (row["id"],))])
    rates = finding_persistence(conn)
    for f in findings:
        f["persistence"] = rates.get((f["code"], f["subject"]))
    snap["_findings"] = findings
    return snap


def previous_snapshot(conn, before_ts):
    row = conn.execute(
        "SELECT id, raw FROM snapshot WHERE ts < ? ORDER BY ts DESC LIMIT 1",
        (before_ts,)).fetchone()
    if not row:
        return None
    snap = _unpack(row["raw"])
    snap["_findings"] = [dict(r) for r in conn.execute(
        "SELECT severity, code, subject, message FROM finding"
        " WHERE snapshot_id=?", (row["id"],))]
    return snap


def device_history(conn, mac, limit=500):
    return [dict(r) for r in conn.execute(
        "SELECT s.ts, d.loss_pct, d.avg_ms, d.jitter_ms, d.ani,"
        " d.noise_floor, d.phy_errors, d.boot_seq, d.signal"
        " FROM device d JOIN snapshot s ON s.id = d.snapshot_id"
        " WHERE d.mac = ? ORDER BY s.ts DESC LIMIT ?", (mac.lower(), limit))][::-1]


def known_devices(conn, window=144, seen_within=6):
    """Every MAC seen recently, with how many consecutive snapshots it has
    been absent — so a device that STAYS gone keeps being reported.

    `seen_within` bounds it to devices seen in the recent past, so a speaker
    genuinely retired from the household ages out instead of alarming forever.
    """
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM snapshot ORDER BY ts DESC LIMIT ?", (window,))]
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    present = {}
    for r in conn.execute(
            "SELECT snapshot_id, mac, room, ip FROM device"
            f" WHERE snapshot_id IN ({marks}) AND mac IS NOT NULL", ids):
        present.setdefault(r["mac"], {})[r["snapshot_id"]] = (r["room"], r["ip"])
    out = {}
    for mac, byid in present.items():
        gap = 0
        for sid in ids:                     # ids are newest-first
            if sid in byid:
                break
            gap += 1
        if gap >= len(ids):                 # never seen in the window
            continue
        last = byid[ids[gap]]
        if gap and gap <= window:
            out[mac] = {"room": last[0], "ip": last[1], "missing_for": gap}
        elif not gap:
            out[mac] = {"room": last[0], "ip": last[1], "missing_for": 0}
    return {m: v for m, v in out.items()
            if v["missing_for"] == 0 or v["missing_for"] <= window}


def finding_persistence(conn, window=144):
    """% of the last `window` snapshots each (code, subject) was present in.

    Separates a standing CONDITION from passing WEATHER, which the page could
    not do. Live 08-13, last 40 snapshots: `high-ani` on The Mula Room (.218)
    was present in 40 of 40 while the same code on The Mula Room (.124) was
    present in 4 — one is worth fixing, the other is noise, and they rendered
    identically. `high-jitter` alone took turns across 14 different speakers.

    Keyed (code, subject) to match `_mark_provisional`, so a finding whose
    measured value drifts still counts as the same ongoing condition. 144
    snapshots ≈ 24 h at the 10-minute cron cadence.
    """
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM snapshot ORDER BY ts DESC LIMIT ?", (window,))]
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    return {(r["code"], r["subject"]): round(100.0 * r["n"] / len(ids))
            for r in conn.execute(
                "SELECT code, subject, COUNT(DISTINCT snapshot_id) AS n"
                f" FROM finding WHERE snapshot_id IN ({marks})"
                " AND code IS NOT NULL GROUP BY code, subject", ids)}


def timeline(conn, limit=50):
    """Findings diffs (warn/crit) between consecutive snapshots, newest first."""
    rows = conn.execute(
        "SELECT s.id, s.ts, f.severity, f.code, f.subject"
        " FROM snapshot s LEFT JOIN finding f"
        " ON f.snapshot_id = s.id AND f.severity != 'info'"
        " ORDER BY s.ts").fetchall()
    snaps, order = {}, []
    for r in rows:
        if r["id"] not in snaps:
            snaps[r["id"]] = {"ts": r["ts"], "keys": set()}
            order.append(r["id"])
        if r["code"]:
            snaps[r["id"]]["keys"].add((r["severity"], r["code"], r["subject"]))
    events = []
    for prev_id, cur_id in zip(order, order[1:]):
        prev, cur = snaps[prev_id]["keys"], snaps[cur_id]["keys"]
        added, resolved = sorted(cur - prev), sorted(prev - cur)
        if added or resolved:
            events.append({
                "ts": snaps[cur_id]["ts"], "id": cur_id,
                "added": [{"severity": s, "code": c, "subject": j}
                          for s, c, j in added],
                "resolved": [{"severity": s, "code": c, "subject": j}
                             for s, c, j in resolved]})
    return events[::-1][:limit]


def all_histories(conn):
    macs = [r["mac"] for r in conn.execute(
        "SELECT DISTINCT mac FROM device WHERE mac IS NOT NULL")]
    return {m: device_history(conn, m) for m in macs}


def prune(conn, keep_days=180):
    """Delete snapshots (and their rows, via cascade) older than keep_days."""
    import datetime
    cutoff = (datetime.datetime.now() -
              datetime.timedelta(days=keep_days)).strftime("%Y-%m-%dT%H:%M:%S")
    conn.execute("PRAGMA foreign_keys=ON")
    cur = conn.execute("DELETE FROM snapshot WHERE ts < ?", (cutoff,))
    conn.commit()
    conn.execute("VACUUM")
    return cur.rowcount


def import_legacy_json(conn, snap):
    """Ingest a sonosdiag.py --json snapshot (the pvecore cron format)."""
    dup = conn.execute("SELECT 1 FROM snapshot WHERE ts=? AND source='sonosdiag'",
                       (snap.get("generated"),)).fetchone()
    if dup:
        return None
    return save_snapshot(conn, snap, findings=(), source="sonosdiag")
