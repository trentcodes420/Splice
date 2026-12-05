from __future__ import annotations

import json
import threading

from splice.util import new_id, utcnow


class Cancelled(Exception):
    pass


class JobManager:
    def __init__(self, db, inline: bool = False):
        self.db = db
        self.inline = inline
        self._cancels: dict[str, threading.Event] = {}

    def submit(self, kind: str, project_id: str | None, payload: dict, fn) -> str:
        job_id = new_id()
        now = utcnow()
        self.db.exec(
            """INSERT INTO jobs
               (id, project_id, kind, status, progress, message, payload_json, created_at, updated_at)
               VALUES (?, ?, ?, 'queued', 0, 'Queued', ?, ?, ?)""",
            (job_id, project_id, kind, json.dumps(payload), now, now),
        )
        cancel = threading.Event()
        self._cancels[job_id] = cancel
        if self.inline:
            self._run(job_id, fn, cancel)
        else:
            threading.Thread(target=self._run, args=(job_id, fn, cancel), daemon=True).start()
        return job_id

    def cancel(self, job_id: str) -> dict:
        event = self._cancels.get(job_id)
        if event:
            event.set()
        job = self.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            raise ValueError("job not found")
        if job["status"] in {"queued", "running"}:
            self._update(job_id, status="cancelled", message="Cancelled")
        return self.get(job_id)

    def get(self, job_id: str) -> dict:
        job = self.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            raise ValueError("job not found")
        return _public_job(job)

    def list(self, project_id: str | None = None) -> list[dict]:
        if project_id:
            rows = self.db.query("SELECT * FROM jobs WHERE project_id=? ORDER BY created_at DESC", (project_id,))
        else:
            rows = self.db.query("SELECT * FROM jobs ORDER BY created_at DESC")
        return [_public_job(row) for row in rows]

    def _run(self, job_id: str, fn, cancel: threading.Event) -> None:
        current = self.db.one("SELECT status FROM jobs WHERE id=?", (job_id,))
        if not current or current["status"] == "cancelled":
            return
        self._update(job_id, status="running", progress=0.01, message="Started")

        def progress(amount: float, message: str) -> None:
            if cancel.is_set():
                raise Cancelled()
            self._update(job_id, status="running", progress=amount, message=message)

        try:
            result = fn(progress, cancel)
            if cancel.is_set():
                raise Cancelled()
            if isinstance(result, dict) and result.get("outcome") == "BLOCKED":
                # Phase 5: an autonomous job that could not finish
                # honestly ends "blocked" with its reasons recorded —
                # never as a silent success.
                reasons = "; ".join(str(reason) for reason in result.get("reasons") or [])
                self._update(job_id, status="blocked", progress=1, message=f"Blocked: {reasons}" if reasons else "Blocked", result=result)
            else:
                self._update(job_id, status="succeeded", progress=1, message="Finished", result=result)
        except Cancelled:
            self._update(job_id, status="cancelled", message="Cancelled")
        except Exception as exc:
            self._update(job_id, status="failed", message=str(exc), error=str(exc))

    def _update(self, job_id: str, status: str, progress: float | None = None, message: str | None = None, result=None, error: str | None = None) -> None:
        fields = ["status=?", "updated_at=?"]
        values: list = [status, utcnow()]
        if progress is not None:
            fields.append("progress=?")
            values.append(progress)
        if message is not None:
            fields.append("message=?")
            values.append(message)
        if result is not None:
            fields.append("result_json=?")
            values.append(json.dumps(result))
        if error is not None:
            fields.append("error=?")
            values.append(error)
        values.append(job_id)
        self.db.exec(f"UPDATE jobs SET {', '.join(fields)} WHERE id=?", tuple(values))


def recover_jobs(db) -> int:
    cur = db.exec(
        "UPDATE jobs SET status='interrupted', message='Interrupted by a restart', updated_at=? WHERE status IN ('running', 'queued')",
        (utcnow(),),
    )
    return cur.rowcount


def _public_job(row: dict) -> dict:
    result = json.loads(row["result_json"]) if row.get("result_json") else None
    payload = json.loads(row["payload_json"]) if row.get("payload_json") else None
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "kind": row["kind"],
        "status": row["status"],
        "progress": row["progress"],
        "message": row["message"],
        "error": row["error"],
        "result": result,
        "payload": payload,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
