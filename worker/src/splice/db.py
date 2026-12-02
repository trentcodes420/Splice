from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  game_name TEXT,
  settings_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS media (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  path TEXT NOT NULL,
  kind TEXT NOT NULL,
  name TEXT NOT NULL,
  probe_json TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  proxy_path TEXT,
  proxy_mapping TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS analyses (
  id TEXT PRIMARY KEY,
  media_id TEXT NOT NULL,
  quality TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  document_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY,
  project_id TEXT,
  media_id TEXT NOT NULL,
  start_ms INTEGER NOT NULL,
  end_ms INTEGER NOT NULL,
  event_type TEXT NOT NULL,
  fact TEXT,
  interpretation TEXT,
  confidence REAL,
  evidence_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS timelines (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  role TEXT NOT NULL,
  document_json TEXT NOT NULL,
  ai_snapshot_json TEXT,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS undo_stack (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL,
  timeline_id TEXT,
  document_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS redo_stack (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL,
  timeline_id TEXT,
  document_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  project_id TEXT,
  kind TEXT NOT NULL,
  status TEXT NOT NULL,
  progress REAL NOT NULL DEFAULT 0,
  message TEXT,
  payload_json TEXT,
  result_json TEXT,
  error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profiles (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  current_version INTEGER NOT NULL,
  document_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profile_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  document_json TEXT NOT NULL,
  reason TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS preferences (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL,
  scope_id TEXT,
  key TEXT NOT NULL,
  value_json TEXT NOT NULL,
  confidence REAL NOT NULL,
  source_project_id TEXT,
  detail TEXT,
  form TEXT NOT NULL DEFAULT 'long',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clips (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  timeline_id TEXT NOT NULL,
  media_id TEXT NOT NULL,
  start_ms INTEGER NOT NULL,
  end_ms INTEGER NOT NULL,
  rank INTEGER NOT NULL,
  status TEXT NOT NULL,
  platform_id TEXT NOT NULL,
  evidence_json TEXT NOT NULL,
  title TEXT,
  metadata_json TEXT,
  render_id TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS performance_notes (
  id TEXT PRIMARY KEY,
  project_id TEXT,
  source TEXT NOT NULL,
  columns_json TEXT NOT NULL,
  rows_json TEXT NOT NULL,
  note TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reference_items (
  id TEXT PRIMARY KEY,
  project_id TEXT,
  origin TEXT NOT NULL,
  locator TEXT NOT NULL,
  media_id TEXT,
  modalities_json TEXT NOT NULL,
  metadata_json TEXT,
  style_profile_allowed INTEGER NOT NULL,
  note TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS renders (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  path TEXT NOT NULL,
  preset TEXT NOT NULL,
  label TEXT,
  probe_json TEXT,
  warnings_json TEXT,
  created_at TEXT NOT NULL
);
"""


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            self._migrate()
            self.conn.commit()

    def exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self.lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def one(self, sql: str, params: tuple = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def _migrate(self) -> None:
        timeline_cols = self._columns("timelines")
        if timeline_cols and "id" not in timeline_cols:
            self.conn.execute("ALTER TABLE timelines RENAME TO timelines_v1")
            self.conn.execute(
                """CREATE TABLE timelines (
                  id TEXT PRIMARY KEY,
                  project_id TEXT NOT NULL,
                  role TEXT NOT NULL,
                  document_json TEXT NOT NULL,
                  ai_snapshot_json TEXT,
                  updated_at TEXT NOT NULL
                )"""
            )
            rows = self.conn.execute("SELECT project_id, document_json, ai_snapshot_json, updated_at FROM timelines_v1")
            for project_id, document, snapshot, updated in rows:
                self.conn.execute(
                    "INSERT INTO timelines (id, project_id, role, document_json, ai_snapshot_json, updated_at) VALUES (?,?,?,?,?,?)",
                    (project_id, project_id, "studio", document, snapshot, updated),
                )
            self.conn.execute("DROP TABLE timelines_v1")
        if "form" not in self._columns("preferences"):
            self.conn.execute("ALTER TABLE preferences ADD COLUMN form TEXT NOT NULL DEFAULT 'long'")
        for table in ("undo_stack", "redo_stack"):
            if "timeline_id" not in self._columns(table):
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN timeline_id TEXT")
        self.conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '2') ON CONFLICT(key) DO UPDATE SET value='2'")

    def _columns(self, table: str) -> list[str]:
        return [row[1] for row in self.conn.execute(f"PRAGMA table_info({table})")]
