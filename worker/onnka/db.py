"""Minimal Supabase (PostgREST) client using the service key. Falls back to a local JSON file in dry-run mode."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx

from .config import settings

log = logging.getLogger("onnka.db")
_DRY = Path(__file__).resolve().parent.parent / "dry-run-output"


class DB:
    def __init__(self) -> None:
        self.enabled = settings.db_ready and not settings.dry_run
        self.http = httpx.Client(
            base_url=f"{settings.supabase_url}/rest/v1",
            headers={"apikey": settings.supabase_key, "Authorization": f"Bearer {settings.supabase_key}", "Content-Type": "application/json"},
            timeout=30,
        )

    # -------------------------------------------------------------- reads
    def select(self, table: str, query: str = "select=*", limit: int = 1000) -> list[dict]:
        if not self.enabled:
            return []
        r = self.http.get(f"/{table}?{query}&limit={limit}")
        r.raise_for_status()
        return r.json()

    def existing(self, table: str, column: str, values: list[str]) -> set[str]:
        """Which of these values already exist (used for dedupe before calling the AI)."""
        out: set[str] = set()
        from urllib.parse import quote

        for i in range(0, len(values), 40):
            chunk = values[i : i + 40]
            if not chunk or not self.enabled:
                continue
            # values (URLs) may contain & ? # % or quotes: escape for PostgREST, then URL-encode
            q = ",".join(quote('"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"', safe="") for v in chunk)
            for row in self.select(table, f"select={column}&{column}=in.({q})", limit=200):
                out.add(row[column])
        return out

    # -------------------------------------------------------------- writes
    def insert(self, table: str, rows: list[dict] | dict, *, upsert_on: str | None = None, ignore_duplicates: bool = False) -> list[dict]:
        rows = rows if isinstance(rows, list) else [rows]
        if not rows:
            return []
        if not self.enabled:
            import uuid

            rows = [{"id": str(uuid.uuid4()), **r} if table not in ("sources", "job_texts", "videos", "barometer") else r for r in rows]
            _DRY.mkdir(exist_ok=True)
            with open(_DRY / f"{table}.jsonl", "a", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
            return rows
        prefer = "return=representation"
        if upsert_on:
            prefer += ",resolution=" + ("ignore-duplicates" if ignore_duplicates else "merge-duplicates")
        r = self.http.post(f"/{table}" + (f"?on_conflict={upsert_on}" if upsert_on else ""), content=json.dumps(rows, default=str), headers={"Prefer": prefer})
        if r.status_code >= 400:
            log.error("insert %s failed: %s %s", table, r.status_code, r.text[:500])
            r.raise_for_status()
        return r.json() if r.text else []

    def update(self, table: str, match: str, values: dict[str, Any]) -> None:
        if not self.enabled:
            if table not in ("sources", "robot_runs"):
                _DRY.mkdir(exist_ok=True)
                with open(_DRY / f"{table}.updates.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps({"match": match, **values}, ensure_ascii=False, default=str) + "\n")
            return
        r = self.http.patch(f"/{table}?{match}", content=json.dumps(values, default=str), headers={"Prefer": "return=minimal"})
        r.raise_for_status()

    def delete(self, table: str, match: str) -> None:
        if not self.enabled:
            return
        r = self.http.delete(f"/{table}?{match}", headers={"Prefer": "return=minimal"})
        r.raise_for_status()

    def rpc(self, fn: str, args: dict | None = None) -> Any:
        if not self.enabled:
            return None
        r = self.http.post(f"/rpc/{fn}", content=json.dumps(args or {}))
        r.raise_for_status()
        return r.json() if r.text else None


db = DB()
