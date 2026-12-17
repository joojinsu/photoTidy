"""마일스톤 1 헬스체크 및 마일스톤 2 핵심 기능(분석/EXIF/중복/정리/복구/UI) 통합 검증 테스트."""

import os
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path
from PIL import Image

# 프로젝트 루트를 sys.path에 추가하여 pytest 직접 실행 시에도 모듈 임포트 보장
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import run_health_check
from src.analyzer import (
    QT_EPOCH_OFFSET,
    analyze_folder,
    build_target_filename,
    extract_photo_date,
    extract_unix_timestamp_from_stem,
)
from src.organizer import PhotoOrganizer


def _create_sample_mp4(path: Path, recorded_utc: datetime) -> None:
    """테스트용 MP4 동영상 컨테이너(ftyp + moov/mvhd 촬영일 메타데이터 포함)를 생성한다."""
    qt_ts = int(recorded_utc.replace(tzinfo=timezone.utc).timestamp()) + QT_EPOCH_OFFSET
    # mvhd version 0 payload: version(1)+flags(3) + creation_time(4) + mod_time(4) + timescale(4) + duration(4)
    mvhd_payload = struct.pack(">IIIIII", 0, qt_ts, qt_ts, 1000, 5000, 0)
    mvhd_box = struct.pack(">I4s", 8 + len(mvhd_payload), b"mvhd") + mvhd_payload
    moov_box = struct.pack(">I4s", 8 + len(mvhd_box), b"moov") + mvhd_box
    ftyp_box = struct.pack(">I4s4sI", 16, b"ftyp", b"isom", 0)
    path.write_bytes(ftyp_box + moov_box)


def _create_sample_image(
    path: Path,
    color: tuple[int, int, int],
    exif_date_str: str | None = None,
    fmt: str = "JPEG",
) -> None:
    """테스트용 이미지 파일(EXIF 촬영일 포함 가능)을 생성한다."""
    img = Image.new("RGB", (64, 64), color=color)
    if exif_date_str:
        exif = img.getexif()
        # 36867: DateTimeOriginal, 306: DateTime
        exif[306] = exif_date_str
        exif[36867] = exif_date_str
        img.save(path, format=fmt, exif=exif.tobytes())
    else:
        img.save(path, format=fmt)


def test_milestone1_health_check() -> None:
    """마일스톤 1 DoD 검증: 에러 없이 단일 빌드 및 헬스체크 성공."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    exit_code = run_health_check()
    assert exit_code == 0


def test_milestone2_exif_and_fallback_extraction(tmp_path: Path) -> None:
    """마일스톤 2: EXIF 촬영일 최우선 추출 및 파일 수정일 폴백 검증."""
    exif_jpg = tmp_path / "sample_exif.jpg"
    _create_sample_image(exif_jpg, (255, 100, 50), exif_date_str="2024:05:18 10:22:33")

    dt, source = extract_photo_date(exif_jpg)
    assert source == "EXIF"
    assert dt == datetime(2024, 5, 18, 10, 22, 33)

    # EXIF가 없는 PNG 파일은 파일 수정일(mtime) 추출
    no_exif_png = tmp_path / "sample_no_exif.png"
    _create_sample_image(no_exif_png, (20, 180, 90), exif_date_str=None, fmt="PNG")
    custom_ts = datetime(2023, 12, 25, 15, 0, 0).timestamp()
    os.utime(no_exif_png, (custom_ts, custom_ts))

    dt_fallback, source_fallback = extract_photo_date(no_exif_png)
    assert source_fallback == "파일 수정일"
    assert dt_fallback.strftime("%Y/%m/%d") == "2023/12/25"

    # MP4 동영상 파일은 moov -> mvhd 메타데이터에서 촬영일 최우선 추출
    sample_mp4 = tmp_path / "family_video.mp4"
    _create_sample_mp4(sample_mp4, datetime(2024, 10, 12, 6, 0, 0))
    dt_video, source_video = extract_photo_date(sample_mp4)
    assert source_video == "동영상 메타데이터"
    assert dt_video.year == 2024 and dt_video.month == 10 and dt_video.day == 12

    # Unix Timestamp 파일명(10자리 초 / 13자리 밀리초) 추출 및 '_날짜' 파일명 생성 검증
    ts_sec = int(datetime(2024, 5, 18, 12, 0, 0).timestamp())
    ts_ms = ts_sec * 1000
    ts_file = tmp_path / f"KakaoTalk_{ts_ms}.jpg"
    _create_sample_image(ts_file, (80, 90, 100), exif_date_str=None)

    extracted_ts = extract_unix_timestamp_from_stem(ts_file.stem)
    assert extracted_ts is not None
    assert extracted_ts.strftime("%Y-%m-%d") == "2024-05-18"

    new_fname, _ = build_target_filename(ts_file)
    assert new_fname == f"KakaoTalk_{ts_ms}_2024-05-18.jpg"

    # 일반 YYYYMMDDHH(예: 2025031512) 형식은 Unix Timestamp로 오인하지 않아야 함
    assert extract_unix_timestamp_from_stem("2025031512") is None


def test_milestone2_full_scenario_copy_move_duplicate_and_undo(tmp_path: Path) -> None:
    """마일스톤 2 DoD 검증:
    폴더 선택 -> 사진 분석(JPG, PNG, HEIC) -> EXIF 날짜 추출 -> 중복 검사 ->
    연도/월/일 자동 생성 정리(복사 & 이동) -> 작업 취소(복구) 전 과정 완주 검증.
    """
    src_dir = tmp_path / "photos_src"
    dst_dir = tmp_path / "photos_sorted"
    src_dir.mkdir()
    dst_dir.mkdir()

    # 1. EXIF 있는 JPG 생성 (2025년 03월 15일)
    jpg_1 = src_dir / "trip_01.jpg"
    _create_sample_image(jpg_1, (10, 20, 30), exif_date_str="2025:03:15 09:15:00")

    # 2. 동일 내용의 중복 JPG 생성 (파일명만 다름 -> SHA-256 중복 감지 대상)
    jpg_dup = src_dir / "trip_01_copy.jpg"
    jpg_dup.write_bytes(jpg_1.read_bytes())

    # 3. EXIF 없는 Unix Timestamp 파일명 PNG 생성 (파일명 뒤에 _날짜 자동 부착 검증)
    ts_2026_int = int(datetime(2026, 8, 1, 18, 30, 0).timestamp())
    png_1 = src_dir / f"{ts_2026_int}.png"
    _create_sample_image(png_1, (100, 200, 150), exif_date_str=None, fmt="PNG")
    expected_png_target_name = f"{ts_2026_int}_2026-08-01.png"

    # 3-1. 아이폰 포맷(HEIC) 이미지 및 MP4 동영상 생성 및 분석 포함 검증
    heic_1 = src_dir / "iphone_photo.heic"
    _create_sample_image(heic_1, (50, 120, 220), exif_date_str="2025:07:20 14:00:00", fmt="HEIF")

    video_1 = src_dir / "vacation_clip.mp4"
    _create_sample_mp4(video_1, datetime(2025, 3, 15, 3, 0, 0))

    # 동영상 제외 옵션(include_videos=False) 테스트
    items_only_photos = analyze_folder(src_dir, dst_dir, date_format="%Y/%m/%d", include_videos=False)
    assert len(items_only_photos) == 4

    # 4. 폴더 분석(동영상 포함 기본값) 및 미리보기 데이터 생성 검증
    items = analyze_folder(src_dir, dst_dir, date_format="%Y/%m/%d", include_videos=True)
    assert len(items) == 5
    assert sum(1 for it in items if it.is_video) == 1

    dup_items = [it for it in items if it.is_duplicate]
    active_items = [it for it in items if not it.is_duplicate]
    assert len(dup_items) == 1
    assert len(active_items) == 4
    assert dup_items[0].selected is False  # 중복 파일은 기본적으로 선택 해제됨

    # 5. [복사(copy) 방식] 날짜별(연도/월/일) 정리 실행 (로컬 SQLite DB 저장 검증)
    history_db = tmp_path / "test_sort_history.db"
    organizer = PhotoOrganizer(history_file=history_db)
    batch_copy = organizer.organize_photos(
        items=items,
        source_root=src_dir,
        target_root=dst_dir,
        mode="copy",
        skip_duplicates=True,
    )

    assert history_db.exists()
    assert len(batch_copy.operations) == 4
    assert (dst_dir / "2025" / "03" / "15" / "trip_01.jpg").exists()
    assert (dst_dir / "2025" / "03" / "15" / "vacation_clip.mp4").exists()
    assert (dst_dir / "2025" / "07" / "20" / "iphone_photo.heic").exists()
    assert (dst_dir / "2026" / "08" / "01" / expected_png_target_name).exists()
    # 원본 파일도 그대로 유지되어야 함 (복사 모드)
    assert jpg_1.exists()
    assert video_1.exists()
    assert heic_1.exists()
    assert png_1.exists()

    # 6. [작업 취소(Undo) - 복사 모드 복구]
    restored_copy_cnt, _ = organizer.undo_last_batch()
    assert restored_copy_cnt == 4
    assert not (dst_dir / "2025" / "03" / "15" / "trip_01.jpg").exists()
    assert not (dst_dir / "2025" / "03" / "15" / "vacation_clip.mp4").exists()
    assert not (dst_dir / "2025" / "07" / "20" / "iphone_photo.heic").exists()
    assert not (dst_dir / "2026" / "08" / "01" / expected_png_target_name).exists()
    # 빈 연도 폴더까지 깔끔히 제거되었는지 확인
    assert not (dst_dir / "2025").exists()

    # 7. [이동(move) 방식] 날짜별(연도/월/일) 정리 실행 및 복구 검증
    items_for_move = analyze_folder(src_dir, dst_dir, date_format="%Y/%m/%d")
    batch_move = organizer.organize_photos(
        items=items_for_move,
        source_root=src_dir,
        target_root=dst_dir,
        mode="move",
        skip_duplicates=True,
    )
    assert len(batch_move.operations) == 4
    assert (dst_dir / "2025" / "03" / "15" / "trip_01.jpg").exists()
    assert (dst_dir / "2025" / "03" / "15" / "vacation_clip.mp4").exists()
    assert not jpg_1.exists()  # 이동되었으므로 원본 폴더에는 없어야 함
    assert not video_1.exists()

    # 8. [작업 취소(Undo) - 이동 모드 복구 및 로컬 SQLite DB 감사 이력 보존 검증]
    restored_move_cnt, _ = organizer.undo_last_batch()
    assert restored_move_cnt == 4
    assert jpg_1.exists()  # 원래 위치로 완벽 복구됨
    assert video_1.exists()
    assert heic_1.exists()
    assert png_1.exists()
    assert not (dst_dir / "2025" / "03" / "15" / "trip_01.jpg").exists()

    # 복구(취소) 이후에도 로컬 SQLite DB에는 2건의 배치 이력이 'UNDONE' 상태로 영구 보존됨
    all_db_batches = organizer.get_all_batches()
    assert len(all_db_batches) == 2
    assert all(b.status == "UNDONE" and b.undone_at is not None for b in all_db_batches)

    # 9. [UI 연동 검증] MainWindow에 분석 결과 바인딩 및 미리보기 테이블/썸네일 동작 확인
    from PySide6.QtWidgets import QApplication
    from src.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(sys.argv)
    window = MainWindow()
    window.src_input.setText(str(src_dir))
    window.dst_input.setText(str(dst_dir))
    re_items = analyze_folder(src_dir, dst_dir, date_format="%Y/%m/%d")
    window._on_analysis_finished(re_items)

    assert window.table.rowCount() == 5
    window.table.selectRow(0)
    window._on_table_selection_changed()
    assert expected_png_target_name in window.lbl_detail_info.text()
    window.close()
    window.deleteLater()
    app.processEvents()
