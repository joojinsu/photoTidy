"""대량 사진·동영상 재분석 속도 향상을 위한 로컬 SQLite 메타데이터 및 해시 캐시 모듈."""

import sqlite3
from contextlib import closing
from pathlib import Path

from src.config import AppConfig


class AnalysisCache:
    """(경로, 크기, 수정시각 ns) 기반 촬영일·해시 캐시를 관리하는 SQLite 저장소 클래스."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path: Path = db_path or (AppConfig.get_app_data_dir() / "analysis_cache.db")
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        try:
            with closing(self._get_connection()) as conn, conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS file_cache (
                        path TEXT PRIMARY KEY,
                        size INTEGER NOT NULL,
                        mtime_ns INTEGER NOT NULL,
                        taken_ts REAL NOT NULL,
                        date_source TEXT NOT NULL,
                        sha256_hash TEXT
                    );
                    """
                )
        except (sqlite3.Error, OSError):
            pass

    def load_entries(
        self, paths: list[Path]
    ) -> dict[str, tuple[int, int, float, str, str | None]]:
        """후보 파일 목록의 캐시된 메타데이터 및 해시 정보를 500개 단위 배치로 조회한다."""
        if not paths or not self.db_path.exists():
            return {}

        result: dict[str, tuple[int, int, float, str, str | None]] = {}
        str_paths = [str(p) for p in paths]
        chunk_size = 500

        try:
            with closing(self._get_connection()) as conn:
                for idx in range(0, len(str_paths), chunk_size):
                    chunk = str_paths[idx : idx + chunk_size]
                    placeholders = ",".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT path, size, mtime_ns, taken_ts, date_source, sha256_hash "
                        f"FROM file_cache WHERE path IN ({placeholders});",
                        chunk,
                    ).fetchall()
                    for r in rows:
                        result[r["path"]] = (
                            int(r["size"]),
                            int(r["mtime_ns"]),
                            float(r["taken_ts"]),
                            str(r["date_source"]),
                            r["sha256_hash"],
                        )
        except (sqlite3.Error, OSError):
            return {}

        return result

    def upsert_entries(
        self, rows: list[tuple[str, int, int, float, str, str | None]]
    ) -> None:
        """분석·계산된 메타데이터 및 SHA-256 해시 정보를 단일 트랜잭션으로 저장한다."""
        if not rows:
            return
        try:
            with closing(self._get_connection()) as conn, conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO file_cache (
                        path, size, mtime_ns, taken_ts, date_source, sha256_hash
                    ) VALUES (?, ?, ?, ?, ?, ?);
                    """,
                    rows,
                )
        except (sqlite3.Error, OSError):
            pass

    def clear(self) -> None:
        """캐시된 모든 항목을 삭제한다."""
        if not self.db_path.exists():
            return
        try:
            with closing(self._get_connection()) as conn, conn:
                conn.execute("DELETE FROM file_cache;")
        except (sqlite3.Error, OSError):
            pass
