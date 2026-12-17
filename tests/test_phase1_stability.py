"""Phase 1 고도화(안정성, 데이터 무결성, DB 최적화, 재귀/동일폴더 분석, UI 안전성) 검증 테스트."""

import logging
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.analyzer import analyze_folder
from src.config import AppConfig, setup_logging
from src.organizer import PhotoOrganizer


def _create_jpg(path: Path, color: tuple[int, int, int], exif_date: str) -> None:
    """테스트용 EXIF 포함 JPEG 이미지를 생성한다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (48, 48), color=color)
    exif = img.getexif()
    exif[306] = exif_date
    exif[36867] = exif_date
    img.save(path, format="JPEG", exif=exif.tobytes())


def test_organize_partial_failure_commits_succeeded_and_allows_undo(
    tmp_path: Path, monkeypatch
) -> None:
    """정리 중 일부 파일이 OSError로 실패해도 작업이 중단되지 않고 성공분 이력이 DB에 저장되어야 한다."""
    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"
    src_dir.mkdir()
    dst_dir.mkdir()

    ok1 = src_dir / "a_ok.jpg"
    fail_file = src_dir / "b_locked.jpg"
    ok2 = src_dir / "c_ok.jpg"
    _create_jpg(ok1, (200, 10, 10), "2025:01:10 10:00:00")
    _create_jpg(fail_file, (10, 200, 10), "2025:01:10 11:00:00")
    _create_jpg(ok2, (10, 10, 200), "2025:01:10 12:00:00")

    items = analyze_folder(src_dir, dst_dir, date_format="%Y/%m/%d")
    assert len(items) == 3

    real_copy2 = shutil.copy2

    def flaky_copy2(src, dst, *args, **kwargs):
        if Path(src).name == "b_locked.jpg":
            raise PermissionError(13, "Permission denied", str(src))
        return real_copy2(src, dst, *args, **kwargs)

    monkeypatch.setattr(shutil, "copy2", flaky_copy2)

    organizer = PhotoOrganizer(history_file=tmp_path / "hist.db")
    batch = organizer.organize_photos(items, src_dir, dst_dir, mode="copy")

    assert len(batch.operations) == 2
    assert batch.failed_count == 1
    assert len(batch.failed_details) == 1
    assert items[1].status_text.startswith("실패")
    assert (dst_dir / "2025" / "01" / "10" / "a_ok.jpg").exists()
    assert (dst_dir / "2025" / "01" / "10" / "c_ok.jpg").exists()

    # 성공한 2건에 대해서는 Undo가 정상 동작해야 함
    restored, _ = organizer.undo_last_batch()
    assert restored == 2
    assert not (dst_dir / "2025" / "01" / "10" / "a_ok.jpg").exists()
    assert not (dst_dir / "2025" / "01" / "10" / "c_ok.jpg").exists()


def test_undo_move_protects_overwrite_and_supports_partial_retry(tmp_path: Path) -> None:
    """move 복구 시 원본 위치에 동일 파일명이 있으면 덮어쓰지 않고 PARTIAL_UNDONE 후 재시도 가능해야 한다."""
    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"
    src_dir.mkdir()
    dst_dir.mkdir()

    f1 = src_dir / "one.jpg"
    f2 = src_dir / "two.jpg"
    _create_jpg(f1, (10, 20, 30), "2025:02:01 09:00:00")
    _create_jpg(f2, (40, 50, 60), "2025:02:01 10:00:00")

    items = analyze_folder(src_dir, dst_dir, date_format="%Y/%m/%d")
    organizer = PhotoOrganizer(history_file=tmp_path / "hist.db")
    organizer.organize_photos(items, src_dir, dst_dir, mode="move")

    # 원본 위치 f1에 사용자가 새로 만든 동명 파일 배치 (덮어쓰기 보호 대상)
    f1.write_bytes(b"NEW_USER_FILE_DO_NOT_OVERWRITE")

    res1 = organizer.undo_last_batch_detailed()
    assert res1.restored_count == 1  # f2만 복구됨
    assert res1.skipped_conflict_count == 1
    assert res1.failed_count == 1
    assert res1.status == "PARTIAL_UNDONE"
    assert f1.read_bytes() == b"NEW_USER_FILE_DO_NOT_OVERWRITE"
    assert (dst_dir / "2025" / "02" / "01" / "one.jpg").exists()
    assert f2.exists()
    assert organizer.has_undoable_batch() is True

    # 충돌 파일 제거 후 재시도하면 남은 1건 마저 복구되어 UNDONE 완료
    f1.unlink()
    res2 = organizer.undo_last_batch_detailed()
    assert res2.restored_count == 1
    assert res2.failed_count == 0
    assert res2.status == "UNDONE"
    assert f1.exists()
    assert not (dst_dir / "2025" / "02" / "01" / "one.jpg").exists()
    assert organizer.has_undoable_batch() is False


def test_db_lightweight_queries_and_lazy_operations(tmp_path: Path) -> None:
    """요약 조회는 operations를 미리 로드하지 않고, 지연 조회 시에만 로드되며 구버전 스키마 마이그레이션을 지원한다."""
    db_path = tmp_path / "legacy.db"
    # 구버전 스키마(restored 컬럼 없음)로 DB 선행 생성
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE sort_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id TEXT UNIQUE NOT NULL,
            mode TEXT NOT NULL,
            source_root TEXT NOT NULL,
            target_root TEXT NOT NULL,
            created_at TEXT NOT NULL,
            created_dirs_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            undone_at TEXT
        );
        CREATE TABLE file_operations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id TEXT NOT NULL,
            source_path TEXT NOT NULL,
            target_path TEXT NOT NULL,
            mode TEXT NOT NULL,
            timestamp TEXT NOT NULL
        );
        INSERT INTO sort_batches (batch_id, mode, source_root, target_root, created_at, status)
        VALUES ('oldbatch01', 'copy', 'C:/src', 'C:/dst', '2025-01-01 00:00:00', 'ACTIVE');
        INSERT INTO file_operations (batch_id, source_path, target_path, mode, timestamp)
        VALUES ('oldbatch01', 'C:/src/a.jpg', 'C:/dst/2025/01/01/a.jpg', 'copy', '2025-01-01 00:00:01');
        """
    )
    conn.close()

    organizer = PhotoOrganizer(history_file=db_path)
    assert organizer.has_undoable_batch() is True

    summaries = organizer.get_batch_summaries()
    assert len(summaries) == 1
    assert summaries[0].total_operations == 1
    assert summaries[0].operations == []  # 지연 조회 확인

    ops = organizer.get_batch_operations("oldbatch01")
    assert len(ops) == 1
    assert ops[0].restored is False


def test_recursive_excludes_target_inside_source(tmp_path: Path) -> None:
    """recursive=True이고 target_dir이 source_dir 내부 하위 폴더일 때 target_dir 내부 파일은 재스캔하지 않는다."""
    src_dir = tmp_path / "Photos"
    target_dir = src_dir / "Sorted"
    sub_dir = src_dir / "Trip"
    src_dir.mkdir()
    target_dir.mkdir()
    sub_dir.mkdir()

    new_photo = sub_dir / "trip_new.jpg"
    already_in_target = target_dir / "2025" / "03" / "01" / "old_sorted.jpg"
    _create_jpg(new_photo, (10, 80, 120), "2025:03:01 12:00:00")
    _create_jpg(already_in_target, (200, 150, 50), "2025:03:01 13:00:00")

    items = analyze_folder(src_dir, target_dir, date_format="%Y/%m/%d", recursive=True)
    scanned_paths = {it.source_path.resolve() for it in items}
    assert new_photo.resolve() in scanned_paths
    assert already_in_target.resolve() not in scanned_paths
    assert len(items) == 1


def test_same_dir_ymd_indexing_and_already_sorted_detection(tmp_path: Path) -> None:
    """동일 폴더 정리 시 YYYY-MM-DD 날짜 폴더 내 파일의 중복 검사 및 이미 정리된 파일 상태 분류를 검증한다."""
    root_dir = tmp_path / "Pictures"
    ymd_dir = root_dir / "2025-04-05"
    root_dir.mkdir()
    ymd_dir.mkdir()

    sorted_photo = ymd_dir / "kept.jpg"
    _create_jpg(sorted_photo, (70, 90, 110), "2025:04:05 15:00:00")

    # 루트에 동일 내용의 중복 파일이 있는 경우
    dup_in_root = root_dir / "kept_dup.jpg"
    dup_in_root.write_bytes(sorted_photo.read_bytes())

    items = analyze_folder(root_dir, root_dir, date_format="%Y-%m-%d", recursive=True)
    by_path = {it.source_path.resolve(): it for it in items}

    assert by_path[sorted_photo.resolve()].is_already_sorted is True
    assert by_path[sorted_photo.resolve()].selected is False
    assert by_path[sorted_photo.resolve()].status_text == "이미 정리됨"

    assert by_path[dup_in_root.resolve()].is_duplicate is True
    assert by_path[dup_in_root.resolve()].selected is False


def test_disk_space_check_same_drive_vs_copy(tmp_path: Path, monkeypatch) -> None:
    """동일 드라이브 이동(move)은 0바이트 요구, 복사(copy)는 합계 용량을 요구하며 부족 시 False를 반환한다."""
    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"
    src_dir.mkdir()
    dst_dir.mkdir()

    img = src_dir / "big.jpg"
    _create_jpg(img, (1, 2, 3), "2025:05:05 10:00:00")
    items = analyze_folder(src_dir, dst_dir)
    items[0].file_size = 5000

    FakeUsage = type("FakeUsage", (), {"total": 10000, "used": 8000, "free": 2000})
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: FakeUsage())

    ok_copy, req_copy, free_copy = PhotoOrganizer.check_disk_space(
        dst_dir, items, "copy", src_dir
    )
    assert ok_copy is False
    assert req_copy == 5000
    assert free_copy == 2000

    ok_move, req_move, _ = PhotoOrganizer.check_disk_space(
        dst_dir, items, "move", src_dir
    )
    assert ok_move is True
    assert req_move == 0


def test_logging_setup_and_db_path_fallback(tmp_path: Path, monkeypatch) -> None:
    """로깅 핸들러 생성 및 읽기 전용 경로 시 %LOCALAPPDATA% DB 폴백을 검증한다."""
    log_dir = tmp_path / "logs"
    logger = setup_logging(log_dir=log_dir)
    logger.info("Phase 1 test log entry")
    for h in logger.handlers:
        h.flush()
    assert (log_dir / AppConfig.LOG_FILENAME).exists()

    # 읽기 전용 경로 시뮬레이션
    readonly_dir = tmp_path / "readonly_program_files"
    readonly_dir.mkdir()
    appdata_dir = tmp_path / "localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(appdata_dir))
    monkeypatch.setattr("src.config.BASE_DIR", readonly_dir)
    monkeypatch.setattr(
        "src.config._is_dir_writable",
        lambda p: Path(p) != readonly_dir,
    )

    resolved_db = AppConfig.get_history_db_path()
    assert resolved_db == appdata_dir / AppConfig.APP_NAME / AppConfig.HISTORY_DB_FILENAME

    # 테스트 후 로거 핸들러 정리
    for h in list(logger.handlers):
        logger.removeHandler(h)
        if hasattr(h, "close"):
            h.close()
    logging.getLogger("src").addHandler(logging.NullHandler())


def test_ui_option_staleness_disables_execute_button(tmp_path: Path) -> None:
    """분석 이후 폴더 또는 날짜 포맷 옵션이 변경되면 실행 버튼이 비활성화되어야 한다."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from src.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(sys.argv)
    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"
    src_dir.mkdir()
    dst_dir.mkdir()
    _create_jpg(src_dir / "p.jpg", (50, 50, 50), "2025:06:01 08:00:00")

    window = MainWindow()
    window.organizer = PhotoOrganizer(history_file=tmp_path / "ui.db")
    window.src_input.setText(str(src_dir))
    window.dst_input.setText(str(dst_dir))
    items = analyze_folder(src_dir, dst_dir, date_format="%Y/%m/%d")
    window._on_analysis_finished(items)

    assert window.btn_execute.isEnabled() is True

    # 날짜 포맷 변경 시 재분석 필요 상태가 되어 실행 버튼이 비활성화되어야 함
    window.combo_date_format.setCurrentIndex(1)
    assert window.btn_execute.isEnabled() is False

    # 원래 포맷으로 복원 시 실행 버튼 다시 활성화
    window.combo_date_format.setCurrentIndex(0)
    assert window.btn_execute.isEnabled() is True

    window.close()
    window.deleteLater()
    app.processEvents()
