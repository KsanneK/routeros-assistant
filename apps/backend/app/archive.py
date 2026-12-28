"""Local quality history. Chat data is limited to Observation metadata."""

import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

from app.quality import Observation, Scores


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=0.25)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    return db


class Archive:
    """One connection owned by the backend event loop, with short transactions."""

    def __init__(self, path: Path):
        self.db = connect(path)
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS chat_results (
                    request_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    metadata TEXT NOT NULL,
                    evaluation TEXT NOT NULL,
                    scores TEXT,
                    vote TEXT CHECK (vote IN ('up','down')),
                    voted_at TEXT
                )
            """)
            # A single backend worker owns live jobs. Their input is never persisted.
            self.db.execute(
                "UPDATE chat_results SET evaluation='cancelled' WHERE evaluation='pending'"
            )

    def record(self, row: Observation) -> None:
        data = asdict(row)
        for key in ("vote", "scores", "evaluation", "request_id"):
            del data[key]
        with self.db:
            self.db.execute(
                "INSERT INTO chat_results(request_id, metadata, evaluation) VALUES (?, ?, ?)",
                (row.request_id, json.dumps(data), row.evaluation),
            )

    def evaluated(self, row: Observation) -> None:
        # Never overwrite a vote that arrived while the evaluator was running.
        with self.db:
            self.db.execute(
                "UPDATE chat_results SET evaluation=?, scores=? WHERE request_id=?",
                (
                    row.evaluation,
                    json.dumps(asdict(row.scores)) if row.scores else None,
                    row.request_id,
                ),
            )

    def vote(self, request_id: str, vote: str | None) -> None:
        with self.db:
            cursor = self.db.execute(
                "UPDATE chat_results SET vote=?, voted_at=CURRENT_TIMESTAMP WHERE request_id=?",
                (vote, request_id),
            )
            if not cursor.rowcount:
                raise sqlite3.DatabaseError("Missing chat result")

    @staticmethod
    def decode(record: sqlite3.Row) -> Observation:
        return Observation(
            **json.loads(record["metadata"]),
            request_id=record["request_id"],
            vote=record["vote"],
            evaluation=record["evaluation"],
            scores=Scores(**json.loads(record["scores"])) if record["scores"] else None,
        )

    def find(self, request_id: str) -> Observation | None:
        record = self.db.execute(
            "SELECT * FROM chat_results WHERE request_id=?", (request_id,)
        ).fetchone()
        return self.decode(record) if record else None

    def recent(self, limit: int) -> list[Observation]:
        records = self.db.execute(
            "SELECT * FROM chat_results ORDER BY rowid DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self.decode(record) for record in reversed(records)]
