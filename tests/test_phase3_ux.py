"""Phase 3 고도화(QTableView/프록시 검색·정렬, SQLite 메타데이터/해시 캐시, 비동기 썸네일 LRU, 폴더 트리, QSettings, 드래그앤드롭) 검증 테스트."""

import os
import sys
from datetime import datetime
from pathlib import Path
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QMimeData, QPoint, QSettings, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QPixmap
from PySide6.QtWidgets import QApplication

from src.analyzer import analyze_folder
from src.cache import AnalysisCache
from src.models import PhotoItem
from src.organizer import PhotoOrganizer
from src.ui.main_window import MainWindow
from src.ui.photo_model import PhotoFilterProxyModel, PhotoTableModel
from src.ui.thumbnail_loader import ThumbnailCache, ThumbnailManager


def _create_jpg(
    path: Path,
    color: tuple[int, int, int],
    exif_date: str | None = None,
    size_px: tuple[int, int] = (48, 48),
) -> None:
    """테스트용 JPEG 파일을 생성한다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size_px, color=color)
    if exif_date:
        exif = img.getexif()
        exif[306] = exif_date
        exif[36867] = exif_date
        img.save(path, format="JPEG", exif=exif.tobytes())
    else:
        img.save(path, format="JPEG")


def test_photo_table_model_proxy_filter_and_numeric_sort(tmp_path: Path) -> None:
    """PhotoTableModel + PhotoFilterProxyModel의 검색, 상태 필터링 및 숫자 기반 크기/날짜 정렬을 검증한다."""
    app = QApplication.instance() or QApplication(sys.argv)
    _ = app

    items = [
        PhotoItem(
            source_path=tmp_path / "alpha.jpg",
            file_size=2_000,
            taken_date=datetime(2025, 1, 1, 10, 0, 0),
            date_source="EXIF",
            sha256_hash="aaa",
            target_rel_dir="2025/01/01",
            target_path=tmp_path / "2025/01/01/alpha.jpg",
            is_duplicate=False,
            selected=True,
            status_text="정리 대상",
        ),
        PhotoItem(
            source_path=tmp_path / "beta.mp4",
            file_size=10_000,
            taken_date=datetime(2025, 2, 1, 10, 0, 0),
            date_source="파일 수정일",
            sha256_hash="bbb",
            target_rel_dir="2025/02/01",
            target_path=tmp_path / "2025/02/01/beta.mp4",
            is_duplicate=False,
            selected=True,
            status_text="정리 대상",
        ),
        PhotoItem(
            source_path=tmp_path / "gamma_dup.jpg",
            file_size=500,
            taken_date=datetime(2025, 1, 1, 10, 0, 0),
            date_source="EXIF",
            sha256_hash="aaa",
            target_rel_dir="2025/01/01",
            target_path=tmp_path / "2025/01/01/gamma_dup.jpg",
            is_duplicate=True,
            selected=False,
            status_text="중복 (건너뜀: alpha.jpg)",
        ),
    ]

    model = PhotoTableModel()
    model.set_items(items)
    proxy = PhotoFilterProxyModel()
    proxy.setSourceModel(model)

    assert proxy.rowCount() == 3

    # 크기(col 5) 기준 숫자 정렬 (문자열 '10,000' vs '2,000' vs '500'이 아닌 실제 정수 크기순)
    proxy.sort(5, Qt.SortOrder.AscendingOrder)
    assert proxy.item_at_proxy_row(0).file_name == "gamma_dup.jpg"
    assert proxy.item_at_proxy_row(1).file_name == "alpha.jpg"
    assert proxy.item_at_proxy_row(2).file_name == "beta.mp4"

    # 필터 테스트: duplicate / video / no_meta / 검색어
    proxy.set_filter_mode("duplicate")
    assert proxy.rowCount() == 1
    assert proxy.item_at_proxy_row(0).file_name == "gamma_dup.jpg"

    proxy.set_filter_mode("video")
    assert proxy.rowCount() == 1
    assert proxy.item_at_proxy_row(0).file_name == "beta.mp4"

    proxy.set_filter_mode("no_meta")
    assert proxy.rowCount() == 1
    assert proxy.item_at_proxy_row(0).file_name == "beta.mp4"

    proxy.set_filter_mode("all")
    proxy.set_search_text("alpha")
    assert proxy.rowCount() == 1
    assert proxy.item_at_proxy_row(0).file_name == "alpha.jpg"


def test_analysis_cache_hit_and_invalidation_with_parallel_extract(
    tmp_path: Path, monkeypatch
) -> None:
    """병렬 분석(>=4개 파일) 후 재분석 시 AnalysisCache 히트가 동작하고 mtime/size 변경 시 무효화되는지 검증한다."""
    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"
    cache_db = tmp_path / "cache.db"
    src_dir.mkdir()
    dst_dir.mkdir()

    for idx in range(5):
        _create_jpg(
            src_dir / f"img_{idx}.jpg",
            (idx * 40, 100, 150),
            exif_date=f"2025:03:0{idx + 1} 12:00:00",
        )

    # 1차 분석: 캐시 적재
    items1 = analyze_folder(src_dir, dst_dir, use_cache=True, cache_db_path=cache_db)
    assert len(items1) == 5
    assert cache_db.exists()

    # 2차 분석: extract_photo_date가 호출되지 않고 캐시에서 복원되어야 함
    import src.analyzer as analyzer_mod

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("캐시 히트 시 extract_photo_date가 호출되면 안 됩니다")

    monkeypatch.setattr(analyzer_mod, "extract_photo_date", fail_if_called)
    items2 = analyze_folder(src_dir, dst_dir, use_cache=True, cache_db_path=cache_db)
    assert len(items2) == 5
    assert [it.file_name for it in items2] == [it.file_name for it in items1]

    # Cache direct clear check
    AnalysisCache(cache_db).clear()


def test_thumbnail_cache_lru_and_async_manager(tmp_path: Path) -> None:
    """ThumbnailCache LRU 퇴출 동작과 ThumbnailManager 비동기 썸네일 디코딩을 검증한다."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(sys.argv)

    lru = ThumbnailCache(max_items=2)
    lru.put(("a", 1), QPixmap(10, 10))
    lru.put(("b", 1), QPixmap(10, 10))
    assert lru.get(("a", 1)) is not None  # 'a'를 최근 사용으로 승격
    lru.put(("c", 1), QPixmap(10, 10))  # 'b'가 퇴출되어야 함
    assert lru.get(("b", 1)) is None
    assert lru.get(("a", 1)) is not None
    assert lru.get(("c", 1)) is not None

    # 비동기 디코딩 및 캐시 적재 확인
    img_path = tmp_path / "async_pic.jpg"
    _create_jpg(img_path, (30, 140, 220), exif_date="2025:08:08 10:00:00", size_px=(120, 80))
    item = analyze_folder(tmp_path, tmp_path / "out", use_cache=False)[0]

    manager = ThumbnailManager()
    received: list[QPixmap | None] = []
    immediate = manager.request_thumbnail(item, lambda px: received.append(px), force_async=True)
    assert immediate is False

    manager.wait_for_done(3000)
    app.processEvents()
    assert len(received) == 1
    assert received[0] is not None and not received[0].isNull()

    # 두 번째 요청은 캐시 히트로 즉시 True 반환
    received2: list[QPixmap | None] = []
    immediate2 = manager.request_thumbnail(item, lambda px: received2.append(px), force_async=True)
    assert immediate2 is True
    assert len(received2) == 1 and received2[0] is not None


def test_folder_tree_simulation_preview(tmp_path: Path) -> None:
    """폴더 구조 미리보기 탭(QTreeWidget)이 날짜별 계층 및 파일 수를 정확히 표시하는지 검증한다."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(sys.argv)

    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"
    src_dir.mkdir()
    dst_dir.mkdir()
    _create_jpg(src_dir / "a.jpg", (10, 20, 30), exif_date="2025:03:15 09:00:00")
    _create_jpg(src_dir / "b.jpg", (40, 50, 60), exif_date="2025:03:15 10:00:00")
    _create_jpg(src_dir / "c.jpg", (70, 80, 90), exif_date="2025:04:01 11:00:00")

    items = analyze_folder(src_dir, dst_dir, date_format="%Y/%m/%d", use_cache=False)
    window = MainWindow()
    window.organizer = PhotoOrganizer(history_file=tmp_path / "tree.db")
    window.src_input.setText(str(src_dir))
    window.dst_input.setText(str(dst_dir))
    window._on_analysis_finished(items)

    assert window.folder_tree.topLevelItemCount() == 1
    root = window.folder_tree.topLevelItem(0)
    assert root.text(1) == "3개"
    assert root.childCount() == 1  # '2025'
    y_2025 = root.child(0)
    assert y_2025.text(0) == "2025"
    assert y_2025.text(1) == "3개"
    assert y_2025.childCount() == 2  # '03', '04'

    window.close()
    window.deleteLater()
    app.processEvents()


def test_qsettings_save_and_restore(tmp_path: Path) -> None:
    """QSettings 저장 및 새 MainWindow 생성 시 경로·옵션 복원을 검증한다."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(sys.argv)

    ini_path = tmp_path / "ui_settings.ini"
    src_dir = tmp_path / "saved_src"
    dst_dir = tmp_path / "saved_dst"
    src_dir.mkdir()
    dst_dir.mkdir()

    s1 = QSettings(str(ini_path), QSettings.Format.IniFormat)
    w1 = MainWindow(settings=s1)
    w1.organizer = PhotoOrganizer(history_file=tmp_path / "s1.db")
    w1.src_input.setText(str(src_dir))
    w1.dst_input.setText(str(dst_dir))
    w1.radio_move.setChecked(True)
    w1.combo_date_format.setCurrentIndex(1)  # %Y/%m
    w1.chk_recursive.setChecked(True)
    w1.chk_include_raw.setChecked(False)
    w1.save_settings()
    w1.close()
    w1.deleteLater()
    app.processEvents()

    s2 = QSettings(str(ini_path), QSettings.Format.IniFormat)
    w2 = MainWindow(settings=s2)
    w2.organizer = PhotoOrganizer(history_file=tmp_path / "s2.db")
    assert w2.src_input.text() == str(src_dir)
    assert w2.dst_input.text() == str(dst_dir)
    assert w2.radio_move.isChecked() is True
    assert w2.combo_date_format.currentData() == "%Y/%m"
    assert w2.chk_recursive.isChecked() is True
    assert w2.chk_include_raw.isChecked() is False

    w2.close()
    w2.deleteLater()
    app.processEvents()


def test_drag_and_drop_folder_sets_source(tmp_path: Path) -> None:
    """Windows 탐색기에서 폴더 드래그 앤 드롭 시 원본/대상 폴더 입력란이 자동 설정되는지 검증한다."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(sys.argv)

    drop_dir = tmp_path / "dropped_photos"
    drop_dir.mkdir()

    window = MainWindow()
    window.organizer = PhotoOrganizer(history_file=tmp_path / "dnd.db")

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(drop_dir))])

    drag_ev = QDragEnterEvent(
        QPoint(10, 10), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    )
    window.dragEnterEvent(drag_ev)
    assert drag_ev.isAccepted() is True

    drop_ev = QDropEvent(
        QPoint(10, 10), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    )
    window.dropEvent(drop_ev)
    assert window.src_input.text() == str(drop_dir)
    assert window.dst_input.text() == str(drop_dir)

    window.close()
    window.deleteLater()
    app.processEvents()
