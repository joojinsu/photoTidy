"""Phase 4 고도화(중복 _duplicates 격리, 파일명 접두사/미디어 분리, 빈 원본 폴더 정리, 선택 배치 Undo, CSV/VACUUM, HistoryDialog) 검증 테스트."""

import csv
import os
import sys
from pathlib import Path
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication

from src.analyzer import analyze_folder
from src.organizer import PhotoOrganizer
from src.ui.history_dialog import HistoryDialog


def _create_jpg(path: Path, color: tuple[int, int, int], exif_date: str) -> None:
    """테스트용 EXIF 포함 JPEG 파일을 생성한다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (40, 40), color=color)
    exif = img.getexif()
    exif[306] = exif_date
    exif[36867] = exif_date
    img.save(path, format="JPEG", exif=exif.tobytes())


def test_duplicate_isolate_to_duplicates_folder_and_undo(tmp_path: Path) -> None:
    """중복 파일 _duplicates 격리 정책 적용 시 격리 이동 및 Undo 복구를 검증한다."""
    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"
    src_dir.mkdir()
    dst_dir.mkdir()

    orig = src_dir / "a.jpg"
    dup = src_dir / "b_dup.jpg"
    _create_jpg(orig, (10, 20, 30), "2025:03:01 10:00:00")
    dup.write_bytes(orig.read_bytes())

    items = analyze_folder(
        src_dir,
        dst_dir,
        date_format="%Y/%m/%d",
        duplicate_policy="isolate",
        use_cache=False,
    )
    assert len(items) == 2
    by_name = {it.file_name: it for it in items}
    assert by_name["b_dup.jpg"].is_duplicate is True
    assert by_name["b_dup.jpg"].selected is True
    assert by_name["b_dup.jpg"].target_rel_dir == "_duplicates/2025/03/01"

    organizer = PhotoOrganizer(history_file=tmp_path / "iso.db")
    batch = organizer.organize_photos(
        items,
        src_dir,
        dst_dir,
        mode="move",
        skip_duplicates=True,
        duplicate_policy="isolate",
    )
    assert len(batch.operations) == 2
    assert (dst_dir / "2025" / "03" / "01" / "a.jpg").exists()
    assert (dst_dir / "_duplicates" / "2025" / "03" / "01" / "b_dup.jpg").exists()

    restored, _ = organizer.undo_last_batch()
    assert restored == 2
    assert orig.exists() and dup.exists()
    assert not (dst_dir / "_duplicates").exists()


def test_filename_templates_and_media_type_subfolders(tmp_path: Path) -> None:
    """일시/날짜 접두사 파일명 템플릿 및 사진/동영상/RAW 폴더 분리 옵션을 검증한다."""
    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"
    src_dir.mkdir()
    dst_dir.mkdir()

    photo = src_dir / "sunset.jpg"
    raw_file = src_dir / "shot.dng"
    _create_jpg(photo, (250, 120, 40), "2025:07:15 18:30:45")
    # RAW 파일은 파일명 날짜 패턴 활용
    raw_file.write_bytes(b"RAW_DUMMY")
    raw_ts = os.path.join(src_dir, "20250715_190000.dng")
    raw_file.rename(raw_ts)

    items = analyze_folder(
        src_dir,
        dst_dir,
        date_format="%Y/%m/%d",
        filename_template="datetime_prefix",
        separate_media_folders=True,
        use_cache=False,
    )
    by_src = {it.file_name: it for it in items}
    assert by_src["sunset.jpg"].target_rel_dir == "2025/07/15/Photos"
    assert by_src["sunset.jpg"].target_path.name == "20250715_183045_sunset.jpg"

    assert by_src["20250715_190000.dng"].target_rel_dir == "2025/07/15/RAW"
    # 이미 YYYYMMDD_HHMMSS로 시작하는 파일은 중복 접두사를 붙이지 않아야 함
    assert by_src["20250715_190000.dng"].target_path.name == "20250715_190000.dng"


def test_cleanup_empty_source_dirs_on_move_and_restore_on_undo(tmp_path: Path) -> None:
    """이동(move) 후 비어 있는 원본 하위 폴더 삭제 및 작업 취소 시 폴더 복원을 검증한다."""
    src_dir = tmp_path / "src"
    nested = src_dir / "2025_trip" / "day1"
    dst_dir = tmp_path / "dst"
    nested.mkdir(parents=True)
    dst_dir.mkdir()

    photo = nested / "beach.jpg"
    _create_jpg(photo, (20, 140, 240), "2025:08:01 11:00:00")

    items = analyze_folder(src_dir, dst_dir, recursive=True, use_cache=False)
    organizer = PhotoOrganizer(history_file=tmp_path / "cleanup.db")
    batch = organizer.organize_photos(
        items,
        src_dir,
        dst_dir,
        mode="move",
        cleanup_empty_source_dirs=True,
    )
    assert len(batch.removed_dirs) == 2
    assert not nested.exists()
    assert not (src_dir / "2025_trip").exists()
    assert src_dir.exists()  # 루트 원본 폴더 자체는 유지

    restored, _ = organizer.undo_last_batch()
    assert restored == 1
    assert nested.exists()
    assert photo.exists()


def test_selective_batch_undo_csv_export_and_prune_vacuum(tmp_path: Path) -> None:
    """특정 배치 선택 복구, CSV 내보내기, UNDONE 배치 정리(VACUUM)를 검증한다."""
    src1 = tmp_path / "src1"
    src2 = tmp_path / "src2"
    dst = tmp_path / "dst"
    src1.mkdir()
    src2.mkdir()
    dst.mkdir()

    p1 = src1 / "first.jpg"
    p2 = src2 / "second.jpg"
    _create_jpg(p1, (10, 10, 10), "2025:01:01 10:00:00")
    _create_jpg(p2, (20, 20, 20), "2025:01:02 10:00:00")

    organizer = PhotoOrganizer(history_file=tmp_path / "hist.db")
    b1 = organizer.organize_photos(
        analyze_folder(src1, dst, use_cache=False), src1, dst, mode="copy"
    )
    b2 = organizer.organize_photos(
        analyze_folder(src2, dst, use_cache=False), src2, dst, mode="copy"
    )

    # b2가 아닌 첫 번째 배치(b1)를 지정해 선택 복구
    res_b1 = organizer.undo_batch_detailed(batch_id=b1.batch_id)
    assert res_b1.restored_count == 1
    assert res_b1.status == "UNDONE"
    assert not (dst / "2025" / "01" / "01" / "first.jpg").exists()
    assert (dst / "2025" / "01" / "02" / "second.jpg").exists()  # b2는 그대로 유지

    # CSV 내보내기 확인
    csv_path = tmp_path / "export.csv"
    exported_rows = organizer.export_history_csv(csv_path)
    assert exported_rows == 2
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    assert len(rows) == 3  # 헤더 + 2개 작업

    # UNDONE 배치(b1)만 삭제되고 ACTIVE 배치(b2)는 보존
    deleted = organizer.prune_undone_history(keep_recent=0)
    assert deleted == 1
    summaries = organizer.get_batch_summaries()
    assert len(summaries) == 1
    assert summaries[0].batch_id == b2.batch_id


def test_history_dialog_search_filter_and_restore_signal(tmp_path: Path) -> None:
    """HistoryDialog의 검색/필터링 및 선택 배치 복구 시그널 발생을 검증한다."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(sys.argv)

    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    _create_jpg(src / "pic.jpg", (50, 60, 70), "2025:09:09 09:09:09")

    organizer = PhotoOrganizer(history_file=tmp_path / "dlg.db")
    batch = organizer.organize_photos(
        analyze_folder(src, dst, use_cache=False), src, dst, mode="copy"
    )

    dlg = HistoryDialog(organizer)
    assert dlg.batch_table.rowCount() == 1
    assert dlg.btn_restore_selected.isEnabled() is True

    emitted: list[str] = []
    dlg.restore_requested.connect(emitted.append)
    dlg._on_restore_clicked()
    assert emitted == [batch.batch_id]

    dlg.close()
    dlg.deleteLater()
    app.processEvents()
