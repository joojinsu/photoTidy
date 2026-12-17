"""Phase 2 고도화(파일명 날짜 파서, QuickTime 메타데이터, EXIF 회전 보정, RAW/사이드카·Live Photo) 검증 테스트."""

import os
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.analyzer import (
    QT_EPOCH_OFFSET,
    analyze_folder,
    build_target_filename,
    extract_date_from_filename,
    extract_photo_date,
    extract_raw_exif_date,
    extract_raw_preview_bytes,
    extract_unix_timestamp_from_stem,
)
from src.organizer import PhotoOrganizer


def _box(box_type: bytes, payload: bytes) -> bytes:
    """ISO BMFF/QuickTime 박스 바이트를 생성한다."""
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def _create_quicktime_mov(
    path: Path,
    mvhd_utc: datetime,
    qt_creation_iso: str,
    fullbox_meta: bool = False,
) -> None:
    """mvhd와 moov->meta->keys/ilst(com.apple.quicktime.creationdate)를 모두 포함한 MOV 파일을 생성한다."""
    qt_ts = int(mvhd_utc.replace(tzinfo=timezone.utc).timestamp()) + QT_EPOCH_OFFSET
    mvhd_payload = struct.pack(">IIIIII", 0, qt_ts, qt_ts, 1000, 3000, 0)
    mvhd_box = _box(b"mvhd", mvhd_payload)

    key_name = b"com.apple.quicktime.creationdate"
    key_entry = struct.pack(">I4s", 8 + len(key_name), b"mdta") + key_name
    keys_payload = struct.pack(">II", 0, 1) + key_entry
    keys_box = _box(b"keys", keys_payload)

    data_payload = struct.pack(">II", 1, 0) + qt_creation_iso.encode("utf-8")
    data_box = _box(b"data", data_payload)
    ilst_item = struct.pack(">II", 8 + len(data_box), 1) + data_box
    ilst_box = _box(b"ilst", ilst_item)

    meta_inner = keys_box + ilst_box
    if fullbox_meta:
        meta_inner = b"\x00\x00\x00\x00" + meta_inner
    meta_box = _box(b"meta", meta_inner)

    moov_box = _box(b"moov", mvhd_box + meta_box)
    ftyp_box = struct.pack(">I4s4sI", 16, b"ftyp", b"qt  ", 0)
    path.write_bytes(ftyp_box + moov_box)


def _build_minimal_tiff_exif(date_str: str) -> bytes:
    """최소 구조의 Little-Endian TIFF EXIF(IFD0 -> ExifIFD -> DateTimeOriginal) 바이트를 생성한다."""
    date_bytes = date_str.encode("ascii") + b"\x00"  # 20 bytes
    # Header(8) + IFD0(2 + 12 + 4 = 18 -> offset 26) + ExifIFD(2 + 12 + 4 = 18 -> offset 44) + string(20)
    header = b"II\x2a\x00" + struct.pack("<I", 8)
    ifd0 = (
        struct.pack("<H", 1)
        + struct.pack("<HHII", 0x8769, 4, 1, 26)  # ExifIFD offset = 26
        + struct.pack("<I", 0)
    )
    exif_ifd = (
        struct.pack("<H", 1)
        + struct.pack("<HHII", 0x9003, 2, len(date_bytes), 44)  # DateTimeOriginal offset = 44
        + struct.pack("<I", 0)
    )
    return header + ifd0 + exif_ifd + date_bytes


def test_filename_date_multi_patterns() -> None:
    """다양한 스마트폰/메신저/스크린샷 파일명 날짜 패턴 파싱 및 오탐 차단을 검증한다."""
    assert extract_date_from_filename("IMG_20240518_143022") == datetime(2024, 5, 18, 14, 30, 22)
    assert extract_date_from_filename("PXL_20240518_053022123") == datetime(2024, 5, 18, 5, 30, 22)
    assert extract_date_from_filename("KakaoTalk_20240518_143022123") == datetime(2024, 5, 18, 14, 30, 22)
    assert extract_date_from_filename("Screenshot_2024-05-18-14-30-22") == datetime(2024, 5, 18, 14, 30, 22)
    assert extract_date_from_filename("2024-05-18 14.30.22") == datetime(2024, 5, 18, 14, 30, 22)
    assert extract_date_from_filename("IMG_20240518_001") == datetime(2024, 5, 18, 0, 0, 0)
    assert extract_date_from_filename("invalid_20249999_120000") is None

    # 식별자 키워드 뒤 10자리 숫자는 Unix Timestamp로 오인하지 않아야 함
    assert extract_unix_timestamp_from_stem("order_1716012345") is None
    assert extract_unix_timestamp_from_stem("tel-1716012345") is None


def test_date_extraction_priority_and_ts_suffix_toggle(tmp_path: Path) -> None:
    """날짜 추출 우선순위(EXIF > 파일명 날짜 > Unix TS > 파일 수정일) 및 접미사 옵션을 검증한다."""
    # 1. EXIF가 있으면 파일명 날짜보다 EXIF 우선
    img_both = tmp_path / "IMG_20230101_000000.jpg"
    img = Image.new("RGB", (32, 32), color=(10, 20, 30))
    exif = img.getexif()
    exif[36867] = "2024:09:09 09:09:09"
    img.save(img_both, format="JPEG", exif=exif.tobytes())

    dt1, src1 = extract_photo_date(img_both)
    assert src1 == "EXIF"
    assert dt1 == datetime(2024, 9, 9, 9, 9, 9)

    # 2. EXIF 없는 파일명 날짜 파일
    kakao_png = tmp_path / "KakaoTalk_20240615_211500123.png"
    Image.new("RGB", (32, 32), color=(40, 50, 60)).save(kakao_png, format="PNG")
    dt2, src2 = extract_photo_date(kakao_png)
    assert src2 == "파일명 날짜"
    assert dt2 == datetime(2024, 6, 15, 21, 15, 0)

    # 3. Unix Timestamp 접미사 옵션 Off/On 비교
    ts_val = int(datetime(2024, 7, 1, 12, 0, 0).timestamp())
    ts_png = tmp_path / f"{ts_val}.png"
    Image.new("RGB", (32, 32), color=(70, 80, 90)).save(ts_png, format="PNG")

    name_on, _ = build_target_filename(ts_png, append_timestamp_date=True)
    name_off, _ = build_target_filename(ts_png, append_timestamp_date=False)
    assert name_on == f"{ts_val}_2024-07-01.png"
    assert name_off == f"{ts_val}.png"


def test_apple_quicktime_creationdate_extraction(tmp_path: Path) -> None:
    """QuickTime com.apple.quicktime.creationdate가 mvhd보다 우선 추출되는지 검증한다."""
    mov_plain = tmp_path / "iphone_plain.mov"
    _create_quicktime_mov(
        mov_plain,
        mvhd_utc=datetime(2020, 1, 1, 0, 0, 0),
        qt_creation_iso="2024-08-15T23:45:10+0900",
        fullbox_meta=False,
    )
    dt_plain, src_plain = extract_photo_date(mov_plain)
    assert src_plain == "동영상 메타데이터"
    assert dt_plain == datetime(2024, 8, 15, 23, 45, 10)

    mov_fullbox = tmp_path / "iphone_fullbox.mov"
    _create_quicktime_mov(
        mov_fullbox,
        mvhd_utc=datetime(2020, 1, 1, 0, 0, 0),
        qt_creation_iso="2025-02-20T08:15:00+09:00",
        fullbox_meta=True,
    )
    dt_full, src_full = extract_photo_date(mov_fullbox)
    assert src_full == "동영상 메타데이터"
    assert dt_full == datetime(2025, 2, 20, 8, 15, 0)


def test_raw_tiff_exif_and_cr3_embedded_exif(tmp_path: Path) -> None:
    """TIFF 기반 RAW(.arw/.dng) 및 임베디드 TIFF를 포함한 .cr3 파일의 EXIF와 JPEG 미리보기 추출을 검증한다."""
    arw_path = tmp_path / "DSC0001.arw"
    arw_path.write_bytes(_build_minimal_tiff_exif("2024:11:03 16:20:30"))
    dt_arw, src_arw = extract_photo_date(arw_path)
    assert src_arw == "EXIF"
    assert dt_arw == datetime(2024, 11, 3, 16, 20, 30)

    # CR3 컨테이너 유사 헤더 내 임베디드 TIFF EXIF + 5KB 임베디드 JPEG 미리보기
    cr3_path = tmp_path / "IMG_9001.cr3"
    fake_jpeg = b"\xff\xd8\xff\xe0" + (b"\x00" * 5000) + b"\xff\xd9"
    cr3_bytes = (
        struct.pack(">I4s4sI", 16, b"ftyp", b"crx ", 0)
        + _box(b"CMT1", _build_minimal_tiff_exif("2025:04:12 07:30:00"))
        + fake_jpeg
    )
    cr3_path.write_bytes(cr3_bytes)
    assert extract_raw_exif_date(cr3_path) == datetime(2025, 4, 12, 7, 30, 0)
    assert extract_raw_preview_bytes(cr3_path) == fake_jpeg


def test_raw_sidecar_and_live_photo_pairing_move_and_undo(tmp_path: Path) -> None:
    """RAW+사이드카(.xmp/.arw.xmp) 및 Live Photo(.heic+.mov+.aae) 동반 이동 및 Undo 복구를 검증한다."""
    src_dir = tmp_path / "camera"
    dst_dir = tmp_path / "sorted"
    src_dir.mkdir()
    dst_dir.mkdir()

    # 1. RAW(.arw) + 동일 stem(.xmp) + 이중 확장자(.arw.xmp)
    arw = src_dir / "DSC0100.arw"
    arw.write_bytes(_build_minimal_tiff_exif("2025:05:01 10:00:00"))
    xmp1 = src_dir / "DSC0100.xmp"
    xmp1.write_text("<xmp>edit1</xmp>", encoding="utf-8")
    xmp2 = src_dir / "DSC0100.arw.xmp"
    xmp2.write_text("<xmp>edit2</xmp>", encoding="utf-8")

    # 2. Live Photo(.heic + 소형 .mov + .aae)
    heic = src_dir / "IMG_5555.heic"
    img = Image.new("RGB", (32, 32), color=(120, 180, 240))
    exif = img.getexif()
    exif[36867] = "2025:06:10 14:20:00"
    img.save(heic, format="HEIF", exif=exif.tobytes())

    live_mov = src_dir / "IMG_5555.mov"
    _create_quicktime_mov(
        live_mov,
        mvhd_utc=datetime(2025, 6, 10, 5, 20, 0),
        qt_creation_iso="2025-06-10T14:20:00+0900",
    )
    aae = src_dir / "IMG_5555.aae"
    aae.write_text("<plist>adjust</plist>", encoding="utf-8")

    items = analyze_folder(
        src_dir,
        dst_dir,
        date_format="%Y/%m/%d",
        include_videos=True,
        include_raw=True,
        include_sidecars=True,
    )
    # Live Photo .mov는 IMG_5555.heic의 동반 파일로 병합되므로 주 항목은 2개(DSC0100.arw, IMG_5555.heic)
    assert len(items) == 2
    by_name = {it.file_name: it for it in items}
    assert set(p.name for p in by_name["DSC0100.arw"].companion_files) == {
        "DSC0100.xmp",
        "DSC0100.arw.xmp",
    }
    assert set(p.name for p in by_name["IMG_5555.heic"].companion_files) == {
        "IMG_5555.mov",
        "IMG_5555.aae",
    }

    organizer = PhotoOrganizer(history_file=tmp_path / "phase2.db")
    batch = organizer.organize_photos(items, src_dir, dst_dir, mode="move")
    assert len(batch.operations) == 6  # 주 2개 + 동반 4개

    assert (dst_dir / "2025" / "05" / "01" / "DSC0100.arw").exists()
    assert (dst_dir / "2025" / "05" / "01" / "DSC0100.xmp").exists()
    assert (dst_dir / "2025" / "05" / "01" / "DSC0100.arw.xmp").exists()
    assert (dst_dir / "2025" / "06" / "10" / "IMG_5555.heic").exists()
    assert (dst_dir / "2025" / "06" / "10" / "IMG_5555.mov").exists()
    assert (dst_dir / "2025" / "06" / "10" / "IMG_5555.aae").exists()
    assert not arw.exists() and not xmp1.exists() and not live_mov.exists()

    restored, _ = organizer.undo_last_batch()
    assert restored == 6
    assert arw.exists() and xmp1.exists() and xmp2.exists()
    assert heic.exists() and live_mov.exists() and aae.exists()


def test_exif_orientation_transpose_in_ui_preview(tmp_path: Path) -> None:
    """EXIF Orientation=6(90도 회전) 가로 이미지가 UI 썸네일에서 세로(height > width)로 보정되는지 검증한다."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from src.ui.main_window import MainWindow

    img_path = tmp_path / "rotated.jpg"
    img = Image.new("RGB", (60, 20), color=(255, 0, 0))
    exif = img.getexif()
    exif[274] = 6  # Orientation: Rotate 90 CW -> 표시 시 20x60 세로 이미지가 되어야 함
    exif[36867] = "2025:07:07 12:00:00"
    img.save(img_path, format="JPEG", exif=exif.tobytes())

    items = analyze_folder(tmp_path, tmp_path / "out")
    assert len(items) == 1

    app = QApplication.instance() or QApplication(sys.argv)
    window = MainWindow()
    window.organizer = PhotoOrganizer(history_file=tmp_path / "ui2.db")
    window._on_analysis_finished(items)
    window.table.selectRow(0)
    window._on_table_selection_changed()

    pixmap = window.lbl_image_preview.pixmap()
    assert not pixmap.isNull()
    assert pixmap.height() > pixmap.width()

    window.close()
    window.deleteLater()
    app.processEvents()
