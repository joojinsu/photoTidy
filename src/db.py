"""로컬 SQLite DB(sort_batches, file_operations) 저장소 및 CSV/VACUUM 관리 모듈."""

import csv
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from src.models import FileOperationRecord, SortBatchRecord


class HistoryRepository:
    """정리 배치 이력 및 개별 파일 복구 상태를 영속 관리하는 SQLite 저장소 클래스."""

    def __init__(self, db_path: Path) -> None:
        self.db_path: Path = db_path
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_db(self) -> None:
        """테이블 스키마 생성 및 구버전 DB 컬럼/인덱스 마이그레이션을 수행한다."""
        with closing(self._get_connection()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sort_batches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_id TEXT UNIQUE NOT NULL,
                    mode TEXT NOT NULL,
                    source_root TEXT NOT NULL,
                    target_root TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    created_dirs_json TEXT NOT NULL DEFAULT '[]',
                    removed_dirs_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    undone_at TEXT
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS file_operations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_id TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    target_path TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    restored INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (batch_id) REFERENCES sort_batches(batch_id) ON DELETE CASCADE
                );
                """
            )

            batch_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(sort_batches);").fetchall()
            }
            if "removed_dirs_json" not in batch_cols:
                conn.execute(
                    "ALTER TABLE sort_batches ADD COLUMN removed_dirs_json TEXT NOT NULL DEFAULT '[]';"
                )

            op_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(file_operations);").fetchall()
            }
            if "restored" not in op_cols:
                conn.execute(
                    "ALTER TABLE file_operations ADD COLUMN restored INTEGER NOT NULL DEFAULT 0;"
                )

            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_file_operations_batch_id ON file_operations(batch_id);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sort_batches_status ON sort_batches(status);"
            )

    @staticmethod
    def _parse_json_list(raw: str | None) -> list[str]:
        try:
            data = json.loads(raw or "[]")
            return [str(x) for x in data] if isinstance(data, list) else []
        except json.JSONDecodeError:
            return []

    def _row_to_batch(
        self,
        row: sqlite3.Row,
        ops: list[FileOperationRecord] | None = None,
        op_count: int | None = None,
    ) -> SortBatchRecord:
        removed_raw = (
            row["removed_dirs_json"] if "removed_dirs_json" in row.keys() else "[]"
        )
        return SortBatchRecord(
            batch_id=row["batch_id"],
            mode=row["mode"],
            source_root=row["source_root"],
            target_root=row["target_root"],
            created_at=row["created_at"],
            operations=ops if ops is not None else [],
            created_dirs=self._parse_json_list(row["created_dirs_json"]),
            removed_dirs=self._parse_json_list(removed_raw),
            status=row["status"],
            undone_at=row["undone_at"],
            operation_count=op_count,
        )

    @staticmethod
    def _row_to_operation(op_row: sqlite3.Row) -> FileOperationRecord:
        return FileOperationRecord(
            source_path=op_row["source_path"],
            target_path=op_row["target_path"],
            mode=op_row["mode"],
            timestamp=op_row["timestamp"],
            op_id=op_row["id"],
            restored=bool(op_row["restored"]) if "restored" in op_row.keys() else False,
        )

    def has_undoable_batch(self) -> bool:
        if not self.db_path.exists():
            return False
        with closing(self._get_connection()) as conn:
            row = conn.execute(
                "SELECT 1 FROM sort_batches WHERE status IN ('ACTIVE', 'PARTIAL_UNDONE') LIMIT 1;"
            ).fetchone()
            return row is not None

    def get_batch_summaries(self) -> list[SortBatchRecord]:
        if not self.db_path.exists():
            return []
        with closing(self._get_connection()) as conn:
            rows = conn.execute(
                """
                SELECT b.*, COUNT(o.id) AS op_count
                FROM sort_batches b
                LEFT JOIN file_operations o ON o.batch_id = b.batch_id
                GROUP BY b.id
                ORDER BY b.id DESC;
                """
            ).fetchall()
            return [
                self._row_to_batch(row, ops=[], op_count=row["op_count"])
                for row in rows
            ]

    def get_batch_operations(
        self, batch_id: str, only_unrestored: bool = False
    ) -> list[FileOperationRecord]:
        if not self.db_path.exists():
            return []
        query = "SELECT * FROM file_operations WHERE batch_id = ?"
        if only_unrestored:
            query += " AND restored = 0"
        query += " ORDER BY id ASC;"
        with closing(self._get_connection()) as conn:
            rows = conn.execute(query, (batch_id,)).fetchall()
            return [self._row_to_operation(op) for op in rows]

    def get_batch_by_id(
        self, batch_id: str, only_unrestored: bool = False
    ) -> SortBatchRecord | None:
        if not self.db_path.exists():
            return None
        with closing(self._get_connection()) as conn:
            row = conn.execute(
                "SELECT * FROM sort_batches WHERE batch_id = ? LIMIT 1;",
                (batch_id,),
            ).fetchone()
        if not row:
            return None
        ops = self.get_batch_operations(batch_id, only_unrestored=only_unrestored)
        return self._row_to_batch(row, ops=ops, op_count=len(ops))

    def get_last_undoable_batch(self) -> SortBatchRecord | None:
        if not self.db_path.exists():
            return None
        with closing(self._get_connection()) as conn:
            row = conn.execute(
                """
                SELECT * FROM sort_batches
                WHERE status IN ('ACTIVE', 'PARTIAL_UNDONE')
                ORDER BY id DESC
                LIMIT 1;
                """
            ).fetchone()
        if not row:
            return None
        ops = self.get_batch_operations(row["batch_id"], only_unrestored=True)
        return self._row_to_batch(row, ops=ops, op_count=len(ops))

    def get_all_batches(self) -> list[SortBatchRecord]:
        if not self.db_path.exists():
            return []
        with closing(self._get_connection()) as conn:
            batch_rows = conn.execute(
                "SELECT * FROM sort_batches ORDER BY id DESC;"
            ).fetchall()
            if not batch_rows:
                return []
            op_rows = conn.execute(
                "SELECT * FROM file_operations ORDER BY id ASC;"
            ).fetchall()

        ops_by_batch: dict[str, list[FileOperationRecord]] = {}
        for op in op_rows:
            ops_by_batch.setdefault(op["batch_id"], []).append(
                self._row_to_operation(op)
            )
        return [
            self._row_to_batch(row, ops=ops_by_batch.get(row["batch_id"], []))
            for row in batch_rows
        ]

    def insert_batch(self, batch: SortBatchRecord) -> None:
        with closing(self._get_connection()) as conn, conn:
            conn.execute(
                """
                INSERT INTO sort_batches (
                    batch_id, mode, source_root, target_root, created_at,
                    created_dirs_json, removed_dirs_json, status, undone_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    batch.batch_id,
                    batch.mode,
                    batch.source_root,
                    batch.target_root,
                    batch.created_at,
                    json.dumps(batch.created_dirs, ensure_ascii=False),
                    json.dumps(batch.removed_dirs, ensure_ascii=False),
                    batch.status,
                    batch.undone_at,
                ),
            )
            conn.executemany(
                """
                INSERT INTO file_operations (
                    batch_id, source_path, target_path, mode, timestamp, restored
                ) VALUES (?, ?, ?, ?, ?, ?);
                """,
                [
                    (
                        batch.batch_id,
                        op.source_path,
                        op.target_path,
                        op.mode,
                        op.timestamp,
                        1 if op.restored else 0,
                    )
                    for op in batch.operations
                ],
            )

    def mark_operations_restored(self, op_ids: list[int]) -> None:
        if not op_ids:
            return
        with closing(self._get_connection()) as conn, conn:
            conn.executemany(
                "UPDATE file_operations SET restored = 1 WHERE id = ?;",
                [(op_id,) for op_id in op_ids],
            )

    def update_batch_undo_status(self, batch_id: str, status: str) -> None:
        undone_time = (
            datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if status == "UNDONE"
            else None
        )
        with closing(self._get_connection()) as conn, conn:
            conn.execute(
                "UPDATE sort_batches SET status = ?, undone_at = ? WHERE batch_id = ?;",
                (status, undone_time, batch_id),
            )

    def export_csv(self, output_path: Path, batch_id: str | None = None) -> int:
        """정리 이력을 UTF-8(BOM 포함) CSV 파일로 내보내고 기록된 행 수를 반환한다."""
        if not self.db_path.exists():
            return 0

        query = """
            SELECT b.batch_id, b.mode, b.status, o.source_path, o.target_path, o.timestamp, o.restored
            FROM file_operations o
            JOIN sort_batches b ON b.batch_id = o.batch_id
        """
        params: tuple[str, ...] = ()
        if batch_id:
            query += " WHERE b.batch_id = ?"
            params = (batch_id,)
        query += " ORDER BY b.id DESC, o.id ASC;"

        with closing(self._get_connection()) as conn:
            rows = conn.execute(query, params).fetchall()

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(
                ["배치 ID", "정리 방식", "배치 상태", "원본 경로", "대상 경로", "처리 시각", "복구 여부"]
            )
            for row in rows:
                writer.writerow(
                    [
                        row["batch_id"],
                        row["mode"],
                        row["status"],
                        row["source_path"],
                        row["target_path"],
                        row["timestamp"],
                        "복구됨" if row["restored"] else "미복구",
                    ]
                )
        return len(rows)

    def prune_undone_batches(self, keep_recent: int = 0) -> int:
        """복구 완료(UNDONE)된 오래된 배치 이력을 삭제하고 SQLite VACUUM을 수행한다."""
        if not self.db_path.exists():
            return 0

        with closing(self._get_connection()) as conn:
            with conn:
                rows = conn.execute(
                    "SELECT batch_id FROM sort_batches WHERE status = 'UNDONE' ORDER BY id DESC;"
                ).fetchall()
                to_delete = [r["batch_id"] for r in rows[max(0, keep_recent) :]]
                if not to_delete:
                    return 0
                placeholders = ",".join("?" for _ in to_delete)
                conn.execute(
                    f"DELETE FROM sort_batches WHERE batch_id IN ({placeholders});",
                    to_delete,
                )
            # VACUUM은 반드시 트랜잭션 외부에서 실행
            conn.execute("VACUUM;")
        return len(to_delete)
