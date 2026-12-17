"""사진 분석 및 정리 작업을 위한 데이터 모델 정의 모듈."""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path


@dataclass
class PhotoItem:
    """개별 사진 파일의 분석 정보 및 정리 예정 메타데이터를 담는 데이터 클래스."""

    source_path: Path
    file_size: int
    taken_date: datetime
    date_source: str  # "EXIF", "동영상 메타데이터", "파일명 타임스탬프" 또는 "파일 수정일"
    sha256_hash: str
    target_rel_dir: str  # 예: "2026/11/09"
    target_path: Path
    is_duplicate: bool = False
    duplicate_of: Path | None = None
    selected: bool = True
    status_text: str = "대기"
    is_already_sorted: bool = False
    companion_files: list[Path] = field(default_factory=list)
    companion_targets: list[Path] = field(default_factory=list)

    @property
    def file_name(self) -> str:
        """원본 파일명을 반환한다."""
        return self.source_path.name

    @property
    def extension(self) -> str:
        """파일 확장자를 소문자로 반환한다."""
        return self.source_path.suffix.lower()

    @property
    def is_video(self) -> bool:
        """동영상 파일 여부를 반환한다."""
        from src.config import AppConfig

        return self.extension in AppConfig.SUPPORTED_VIDEO_EXTENSIONS

    @property
    def is_raw(self) -> bool:
        """RAW 사진 파일 여부를 반환한다."""
        from src.config import AppConfig

        return self.extension in AppConfig.SUPPORTED_RAW_EXTENSIONS

    @property
    def has_companions(self) -> bool:
        """동반 정리할 사이드카/Live Photo 파일 존재 여부를 반환한다."""
        return bool(self.companion_files)

    @property
    def formatted_date(self) -> str:
        """촬영일을 YYYY-MM-DD HH:MM:SS 문자열로 반환한다."""
        return self.taken_date.strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class FileOperationRecord:
    """단일 파일의 정리(복사/이동) 실행 결과를 기록하는 데이터 클래스."""

    source_path: str
    target_path: str
    mode: str  # "copy" 또는 "move"
    timestamp: str
    op_id: int | None = None
    restored: bool = False


@dataclass
class SortBatchRecord:
    """한 번의 일괄 정리 작업 전체 이력을 로컬 DB에 저장하고 작업 취소(복구)에 사용하는 클래스."""

    batch_id: str
    mode: str  # "copy" 또는 "move"
    source_root: str
    target_root: str
    created_at: str
    operations: list[FileOperationRecord] = field(default_factory=list)
    created_dirs: list[str] = field(default_factory=list)
    removed_dirs: list[str] = field(default_factory=list)
    status: str = "ACTIVE"  # "ACTIVE", "PARTIAL_UNDONE", "UNDONE"
    undone_at: str | None = None
    failed_count: int = 0
    failed_details: list[tuple[str, str]] = field(default_factory=list)
    operation_count: int | None = None

    @property
    def total_operations(self) -> int:
        """로드된 작업 목록 또는 요약 카운트 기반 총 파일 수를 반환한다."""
        return len(self.operations) if self.operations else (self.operation_count or 0)


@dataclass
class UndoResult:
    """작업 취소(복구) 실행 결과 및 실패/충돌 상세 정보를 담는 데이터 클래스."""

    batch_id: str | None
    restored_count: int
    failed_count: int
    skipped_conflict_count: int
    status: str  # "UNDONE", "PARTIAL_UNDONE", "ACTIVE", "NONE"
    message: str
    failures: list[tuple[str, str]] = field(default_factory=list)

