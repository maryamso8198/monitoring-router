"""SQLite storage for periodic MikroTik monitoring snapshots."""
import sqlite3
import threading
import time
from pathlib import Path
from datetime import datetime


class MonitoringHistory:
    def __init__(self, db_path="monitoring_history.db", retention_days=30):
        self.db_path = Path(db_path)
        self.retention_days = max(1, int(retention_days))
        self._lock = threading.Lock()
        self._last_sample = 0.0
        self._init_db()

    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS system_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                router_id TEXT NOT NULL,
                sampled_at TEXT NOT NULL,
                cpu_percent REAL,
                ram_percent REAL,
                uptime TEXT
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS interface_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                router_id TEXT NOT NULL,
                sampled_at TEXT NOT NULL,
                interface_name TEXT NOT NULL,
                is_running INTEGER,
                rx_bps REAL,
                tx_bps REAL,
                rx_total_bytes INTEGER,
                tx_total_bytes INTEGER,
                rx_errors INTEGER,
                tx_errors INTEGER,
                rx_drops INTEGER,
                tx_drops INTEGER
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_system_router_time ON system_samples(router_id, sampled_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_iface_router_time ON interface_samples(router_id, sampled_at)")

    def sample(self, router_id, resource, interfaces, interval_seconds=60):
        """Store a successful poll only when the configured sample interval elapsed."""
        now_mono = time.monotonic()
        with self._lock:
            if now_mono - self._last_sample < max(1, interval_seconds):
                return False
            self._last_sample = now_mono
            sampled_at = datetime.now().isoformat(timespec="seconds")
            cpu = getattr(resource, "cpu_load", None)
            ram = getattr(resource, "memory_usage_percent", None)
            uptime = getattr(resource, "uptime", "")
            with self._connect() as conn:
                conn.execute("INSERT INTO system_samples(router_id,sampled_at,cpu_percent,ram_percent,uptime) VALUES(?,?,?,?,?)",
                           (router_id, sampled_at, cpu, ram, uptime))
                for iface in interfaces:
                    conn.execute("""INSERT INTO interface_samples(
                        router_id,sampled_at,interface_name,is_running,rx_bps,tx_bps,
                        rx_total_bytes,tx_total_bytes,rx_errors,tx_errors,rx_drops,tx_drops
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (router_id, sampled_at, iface.name, int(bool(iface.running)),
                     getattr(iface, "rx_bps", 0), getattr(iface, "tx_bps", 0),
                     getattr(iface, "total_rx_bytes", getattr(iface, "rx_byte", 0)),
                     getattr(iface, "total_tx_bytes", getattr(iface, "tx_byte", 0)),
                     getattr(iface, "rx_error", 0), getattr(iface, "tx_error", 0),
                     getattr(iface, "rx_drop", 0), getattr(iface, "tx_drop", 0)))
                cutoff = datetime.now().timestamp() - self.retention_days * 86400
                cutoff_iso = datetime.fromtimestamp(cutoff).isoformat(timespec="seconds")
                conn.execute("DELETE FROM system_samples WHERE sampled_at < ?", (cutoff_iso,))
                conn.execute("DELETE FROM interface_samples WHERE sampled_at < ?", (cutoff_iso,))
            return True

    def get_system(self, router_id, hours=1):
        hours = min(max(float(hours), 0.1), 24 * 30)
        cutoff = datetime.fromtimestamp(datetime.now().timestamp() - hours * 3600).isoformat(timespec="seconds")
        with self._connect() as conn:
            rows = conn.execute("SELECT sampled_at,cpu_percent,ram_percent,uptime FROM system_samples WHERE router_id=? AND sampled_at>=? ORDER BY sampled_at",
                              (router_id, cutoff)).fetchall()
        return [{"timestamp": r[0], "cpu_percent": r[1], "ram_percent": r[2], "uptime": r[3]} for r in rows]

    def get_interfaces(self, router_id, hours=1, interface_name=None):
        hours = min(max(float(hours), 0.1), 24 * 30)
        cutoff = datetime.fromtimestamp(datetime.now().timestamp() - hours * 3600).isoformat(timespec="seconds")
        query = "SELECT sampled_at,interface_name,is_running,rx_bps,tx_bps,rx_total_bytes,tx_total_bytes,rx_errors,tx_errors,rx_drops,tx_drops FROM interface_samples WHERE router_id=? AND sampled_at>=?"
        params = [router_id, cutoff]
        if interface_name:
            query += " AND interface_name=?"
            params.append(interface_name)
        query += " ORDER BY sampled_at,interface_name"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [{"timestamp": r[0], "interface": r[1], "running": bool(r[2]), "rx_bps": r[3], "tx_bps": r[4],
                 "rx_total_bytes": r[5], "tx_total_bytes": r[6], "rx_errors": r[7], "tx_errors": r[8],
                 "rx_drops": r[9], "tx_drops": r[10]} for r in rows]
    def get_status(self, router_id, interval_seconds=60):
        """Return collection timing statistics derived from stored system samples."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT sampled_at FROM system_samples WHERE router_id=? ORDER BY sampled_at DESC LIMIT 20",
                (router_id,),
            ).fetchall()
            total_24h = conn.execute(
                "SELECT COUNT(*) FROM system_samples WHERE router_id=? AND sampled_at>=?",
                (router_id, datetime.fromtimestamp(datetime.now().timestamp()-86400).isoformat(timespec="seconds")),
            ).fetchone()[0]
        timestamps = [datetime.fromisoformat(row[0]) for row in rows]
        latest = timestamps[0].isoformat(timespec="seconds") if timestamps else None
        intervals = [(timestamps[i] - timestamps[i+1]).total_seconds() for i in range(len(timestamps)-1)]
        intervals = [value for value in intervals if value > 0]
        average_interval = round(sum(intervals)/len(intervals), 1) if intervals else None
        age_seconds = round((datetime.now() - timestamps[0]).total_seconds(), 1) if timestamps else None
        return {
            "latest_sample_at": latest,
            "sample_age_seconds": age_seconds,
            "samples_24h": total_24h,
            "configured_interval_seconds": max(1, int(interval_seconds)),
            "average_interval_seconds": average_interval,
        }

