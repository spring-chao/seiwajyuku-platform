"""Single-instance delivery queue. Stored rows contain no raw messages, names or tokens."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock
from uuid import uuid4

from .platform import CST, Notice


def owner_key(corp, bot, uid, actor):
    return hashlib.sha256(json.dumps([corp, bot, uid, actor]).encode()).hexdigest()


def stamp(dt):
    return dt.astimezone(CST).isoformat(timespec="minutes")[:16]


def local_time(value):
    return datetime.fromisoformat(value).replace(tzinfo=CST)


def describe(row):
    timing = "每天 " + row["at"][11:] if row["kind"] == "daily" else row["at"].replace("T", " ")
    title = {"daily": "运营简报", "call": "回访提醒", "todo": "待办提醒"}[row["kind"]]
    return f"#{row['id']} {timing} {title}" + ("" if row["delivery"] else "（离线）")


class ScheduleBook:
    """A single worker owns the file. Claim before sending, never blindly resend on timeout."""
    def __init__(self, path: Path):
        self.path = path
        self.lock = Lock()
        if not path.parent.is_dir():
            raise ValueError("missing private runtime directory")
        self._read()

    def _read(self):
        if not self.path.exists():
            return []
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if data["version"] != 1 or not isinstance(data["jobs"], list):
            raise ValueError("invalid schedule store")
        return data["jobs"]

    def _save(self, jobs):
        # Keep only a bounded set of past delivery receipts for local diagnostics.
        live = [r for r in jobs if r["active"]]
        history = [r for r in jobs if not r["active"]][-128:]
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".wecom-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "jobs": live + history}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def active(self, owner):
        with self.lock:
            return [row for row in self._read() if row["owner"] == owner and row["active"]]

    def apply(self, owner, command, now, delivery):
        with self.lock:
            jobs = self._read()
            active = [r for r in jobs if r["owner"] == owner and r["active"]]
            if command["kind"] == "remove":
                target = next((r for r in active if r["id"] == command["id"]), None)
                if not target:
                    raise Notice("提醒已结束或不属于当前账号。")
                target.update(active=False, status="cancelled")
                self._save(jobs)
                return "已取消 " + describe(target)
            kind, at, member = command["kind"], command["at"], command.get("member_id")
            if local_time(at) <= now:
                raise Notice("提醒时间已过，请重新设置。")
            for row in active:
                if (row["kind"], row["at"], row["member_id"], row["delivery"]) == (kind, at, member, delivery):
                    return "已存在相同安排 " + describe(row)
                if kind == "daily" and row["kind"] == kind:
                    row.update(active=False, status="replaced")
            if sum(r["active"] for r in active) >= 20:
                raise Notice("已有 20 项安排，请先取消不需要的提醒。")
            row = dict(id=uuid4().hex[:8], owner=owner, kind=kind, at=at,
                       member_id=member, active=True, status="pending", delivery=delivery)
            jobs.append(row)
            self._save(jobs)
            return "已登记 " + describe(row)

    def due(self, now):
        with self.lock:
            return [j for j in self._read() if j["active"] and j["delivery"] and local_time(j["at"]) <= now]

    def claim(self, job, now, missed=False):
        with self.lock:
            jobs = self._read()
            if job not in jobs or not job["active"] or local_time(job["at"]) > now:
                return False
            row = jobs[jobs.index(job)]
            row.update(status="missed" if missed else "uncertain", last=job["at"])
            if row["kind"] == "daily":
                next_at = local_time(row["at"]).replace(year=now.year, month=now.month, day=now.day)
                row["at"] = stamp(next_at if next_at > now else next_at + timedelta(days=1))
            else:
                row["active"] = False
            self._save(jobs)
            return True

    def delivered(self, job):
        with self.lock:
            jobs = self._read()
            for row in jobs:
                if (row["owner"] == job["owner"] and row["id"] == job["id"]
                        and row.get("last") == job["at"] and row["status"] == "uncertain"):
                    row["status"] = "delivered"
                    self._save(jobs)
                    return
