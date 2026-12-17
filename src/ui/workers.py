"""대량 사진 분석, 파일 정리, 작업 복구 시 UI 응답성을 유지하기 위한 QThread 워커 모듈."""

from pathlib import Path
from PySide6.QtCore import QThread, Signal

from src.analyzer import analyze_folder
from src.models import PhotoItem, SortBatchRecord
from src.organizer import PhotoOrganizer


class AnalyzeWorker(QThread):
    """백그라운드에서 폴더 내 사진들을 고속 분석하고 EXIF/지연 해시를 추출하는 워커 스레드."""

    progress_changed = Signal(int, int, str)
    analysis_finished = Signal(list)
    error_occurred = Signal(str)

    def __init__(
        self,
        source_dir: Path,
        target_dir: Path,
        date_format: str,
        recursive: bool = False,
        include_videos: bool = True,
        include_raw: bool = True,
        include_sidecars: bool = True,
        append_timestamp_date: bool = True,
        duplicate_policy: str = "skip",
        filename_template: str = "original",
        separate_media_folders: bool = False,
    ) -> None:
        super().__init__()
        self.source_dir = source_dir
        self.target_dir = target_dir
        self.date_format = date_format
        self.recursive = recursive
        self.include_videos = include_videos
        self.include_raw = include_raw
        self.include_sidecars = include_sidecars
        self.append_timestamp_date = append_timestamp_date
        self.duplicate_policy = duplicate_policy
        self.filename_template = filename_template
        self.separate_media_folders = separate_media_folders
        self._cancelled = False

    def request_cancel(self) -> None:
        """진행 중인 분석 작업의 중단을 요청한다."""
        self._cancelled = True

    def run(self) -> None:
        """스레드 메인 실행 로직."""
        try:
            items = analyze_folder(
                source_dir=self.source_dir,
                target_dir=self.target_dir,
                date_format=self.date_format,
                recursive=self.recursive,
                include_videos=self.include_videos,
                include_raw=self.include_raw,
                include_sidecars=self.include_sidecars,
                append_timestamp_date=self.append_timestamp_date,
                duplicate_policy=self.duplicate_policy,
                filename_template=self.filename_template,
                separate_media_folders=self.separate_media_folders,
                progress_callback=lambda cur, tot, name: self.progress_changed.emit(
                    cur, tot, name
                ),
                cancel_check=lambda: self._cancelled,
            )
            self.analysis_finished.emit(items)
        except Exception as exc:
            self.error_occurred.emit(str(exc))


class OrganizeWorker(QThread):
    """백그라운드에서 사진 복사/이동 정리를 수행하는 워커 스레드."""

    progress_changed = Signal(int, int, str)
    organize_finished = Signal(object)  # SortBatchRecord
    error_occurred = Signal(str)

    def __init__(
        self,
        organizer: PhotoOrganizer,
        items: list[PhotoItem],
        source_root: Path,
        target_root: Path,
        mode: str,
        skip_duplicates: bool,
        duplicate_policy: str = "skip",
        cleanup_empty_source_dirs: bool = False,
    ) -> None:
        super().__init__()
        self.organizer = organizer
        self.items = items
        self.source_root = source_root
        self.target_root = target_root
        self.mode = mode
        self.skip_duplicates = skip_duplicates
        self.duplicate_policy = duplicate_policy
        self.cleanup_empty_source_dirs = cleanup_empty_source_dirs
        self._cancelled = False

    def request_cancel(self) -> None:
        """진행 중인 정리 작업의 중단을 요청한다."""
        self._cancelled = True

    def run(self) -> None:
        """스레드 메인 실행 로직."""
        try:
            batch: SortBatchRecord = self.organizer.organize_photos(
                items=self.items,
                source_root=self.source_root,
                target_root=self.target_root,
                mode=self.mode,
                skip_duplicates=self.skip_duplicates,
                duplicate_policy=self.duplicate_policy,
                cleanup_empty_source_dirs=self.cleanup_empty_source_dirs,
                progress_callback=lambda cur, tot, name: self.progress_changed.emit(
                    cur, tot, name
                ),
                cancel_check=lambda: self._cancelled,
            )
            self.organize_finished.emit(batch)
        except Exception as exc:
            self.error_occurred.emit(str(exc))


class UndoWorker(QThread):
    """백그라운드에서 대량 파일의 작업 취소(복구)를 비동기로 수행하는 워커 스레드."""

    progress_changed = Signal(int, int, str)
    undo_finished = Signal(object)  # UndoResult
    error_occurred = Signal(str)

    def __init__(self, organizer: PhotoOrganizer, batch_id: str | None = None) -> None:
        super().__init__()
        self.organizer = organizer
        self.batch_id = batch_id
        self._cancelled = False

    def request_cancel(self) -> None:
        """진행 중인 작업 취소(복구)의 중단을 요청한다."""
        self._cancelled = True

    def run(self) -> None:
        """스레드 메인 실행 로직."""
        try:
            result = self.organizer.undo_batch_detailed(
                batch_id=self.batch_id,
                progress_callback=lambda cur, tot, name: self.progress_changed.emit(
                    cur, tot, name
                ),
                cancel_check=lambda: self._cancelled,
            )
            self.undo_finished.emit(result)
        except Exception as exc:
            self.error_occurred.emit(str(exc))
