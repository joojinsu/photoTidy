"""환경 변수(.env) 로드 및 애플리케이션 전역 설정·로깅 모듈."""

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from dotenv import load_dotenv

# PyInstaller(.exe) 실행 환경과 일반 Python 스크립트 환경을 모두 지원하도록 경로 설정
if getattr(sys, "frozen", False):
    # .exe 파일이 위치한 폴더를 기본 실행 경로로 사용
    APP_RUNTIME_DIR = Path(sys.executable).resolve().parent
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", APP_RUNTIME_DIR))
else:
    APP_RUNTIME_DIR = Path(__file__).resolve().parent.parent
    BUNDLE_DIR = APP_RUNTIME_DIR

# .exe 옆에 .env가 있으면 우선 로드하고, 없으면 번들 내부 .env 로드
ENV_PATH = (
    APP_RUNTIME_DIR / ".env"
    if (APP_RUNTIME_DIR / ".env").exists()
    else BUNDLE_DIR / ".env"
)
load_dotenv(dotenv_path=ENV_PATH)

BASE_DIR = APP_RUNTIME_DIR


class AppConfig:
    """애플리케이션 환경 설정을 관리하는 클래스."""

    APP_NAME: str = os.getenv("APP_NAME", "PhotoTidy")
    APP_TITLE: str = os.getenv("APP_TITLE", "PhotoTidy - 윈도우 폴더 날짜별 사진 정리")
    APP_VERSION: str = os.getenv("APP_VERSION", "1.0.0")

    # 지원 확장자 세트 (사진 + 동영상, 소문자 정규화)
    _raw_exts: str = os.getenv(
        "SUPPORTED_EXTENSIONS",
        ".jpg,.jpeg,.png,.heic,.heif,.webp,.bmp,.tiff,.mp4,.mov,.avi,.mkv,.wmv,.m4v,.3gp,.webm,.mts,.m2ts",
    )
    SUPPORTED_EXTENSIONS: tuple[str, ...] = tuple(
        ext.strip().lower() for ext in _raw_exts.split(",") if ext.strip()
    )

    _raw_video_exts: str = os.getenv(
        "SUPPORTED_VIDEO_EXTENSIONS",
        ".mp4,.mov,.avi,.mkv,.wmv,.m4v,.3gp,.webm,.mts,.m2ts",
    )
    SUPPORTED_VIDEO_EXTENSIONS: tuple[str, ...] = tuple(
        ext.strip().lower() for ext in _raw_video_exts.split(",") if ext.strip()
    )

    SUPPORTED_IMAGE_EXTENSIONS: tuple[str, ...] = tuple(
        set(SUPPORTED_EXTENSIONS) - set(SUPPORTED_VIDEO_EXTENSIONS)
    )

    # 지원하는 RAW 사진 확장자 목록 (소문자 정규화)
    _raw_photo_exts: str = os.getenv(
        "SUPPORTED_RAW_EXTENSIONS",
        ".cr2,.cr3,.nef,.arw,.dng,.orf,.raf,.rw2,.pef,.srw",
    )
    SUPPORTED_RAW_EXTENSIONS: tuple[str, ...] = tuple(
        ext.strip().lower() for ext in _raw_photo_exts.split(",") if ext.strip()
    )

    # 동반 정리할 사이드카 메타데이터 확장자 목록
    _raw_sidecar_exts: str = os.getenv(
        "SUPPORTED_SIDECAR_EXTENSIONS",
        ".xmp,.aae,.thm,.dop",
    )
    SUPPORTED_SIDECAR_EXTENSIONS: tuple[str, ...] = tuple(
        ext.strip().lower() for ext in _raw_sidecar_exts.split(",") if ext.strip()
    )

    # 날짜별 폴더 생성 포맷 (연도/월/일)
    DEFAULT_DATE_FORMAT: str = os.getenv("DEFAULT_DATE_FORMAT", "%Y/%m/%d")

    # Unix Timestamp 파일명 뒤에 추가할 날짜 포맷 (예: _2026-11-09)
    TIMESTAMP_SUFFIX_FORMAT: str = os.getenv("TIMESTAMP_SUFFIX_FORMAT", "%Y-%m-%d")

    # Unix Timestamp 파일명 뒤 '_날짜' 자동 부착 기본값
    DEFAULT_APPEND_TIMESTAMP_SUFFIX: bool = (
        os.getenv("APPEND_TIMESTAMP_SUFFIX", "true").strip().lower()
        in ("1", "true", "yes", "on")
    )

    # 기본 정리 방식 ('copy' 또는 'move')
    DEFAULT_SORT_MODE: str = os.getenv("DEFAULT_SORT_MODE", "copy").lower()

    # 작업 취소 및 이력 저장 로컬 SQLite DB 파일명
    HISTORY_DB_FILENAME: str = os.getenv(
        "HISTORY_DB_FILENAME",
        os.getenv("HISTORY_FILENAME", "sort_history.db"),
    )

    # 회전 로그 파일명
    LOG_FILENAME: str = os.getenv("LOG_FILENAME", "app.log")

    @classmethod
    def get_app_data_dir(cls) -> Path:
        """쓰기 가능한 애플리케이션 데이터 디렉터리를 반환한다 (필요 시 %LOCALAPPDATA% 폴백)."""
        if _is_dir_writable(BASE_DIR):
            return BASE_DIR
        local_app_data = os.getenv("LOCALAPPDATA") or str(Path.home())
        fallback_dir = Path(local_app_data) / cls.APP_NAME
        fallback_dir.mkdir(parents=True, exist_ok=True)
        return fallback_dir

    @classmethod
    def get_history_db_path(cls, target_dir: Path | None = None) -> Path:
        """작업 이력 로컬 SQLite DB 파일 경로를 반환한다."""
        if target_dir and target_dir.exists() and _is_dir_writable(target_dir):
            return target_dir / cls.HISTORY_DB_FILENAME
        return cls.get_app_data_dir() / cls.HISTORY_DB_FILENAME

    @classmethod
    def get_history_file_path(cls, target_dir: Path | None = None) -> Path:
        """하위 호환성을 위한 이력 DB 파일 경로 반환 메서드."""
        return cls.get_history_db_path(target_dir)


def _is_dir_writable(directory: Path) -> bool:
    """디렉터리에 실제 파일 생성/삭제가 가능한지 검증한다."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe_file = directory / f".write_test_{os.getpid()}"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink()
        return True
    except OSError:
        return False


def setup_logging(log_dir: Path | None = None) -> logging.Logger:
    """회전 파일 핸들러 기반 애플리케이션 로거를 초기화한다."""
    logger = logging.getLogger("src")
    logger.setLevel(logging.INFO)

    # 중복 핸들러 등록 방지 (log_dir이 명시된 경우 해당 경로 핸들러 확인)
    resolved_dir = log_dir if log_dir is not None else (AppConfig.get_app_data_dir() / "logs")
    log_path = resolved_dir / AppConfig.LOG_FILENAME

    for handler in logger.handlers:
        if isinstance(handler, RotatingFileHandler) and Path(handler.baseFilename) == log_path.resolve():
            return logger

    try:
        resolved_dir.mkdir(parents=True, exist_ok=True)
        # 기존 테스트/호출에서 다른 경로의 RotatingFileHandler가 붙어있으면 유지하거나 log_dir 명시 시 교체
        if log_dir is not None:
            for existing in list(logger.handlers):
                if isinstance(existing, RotatingFileHandler):
                    logger.removeHandler(existing)
                    existing.close()

        if not any(isinstance(h, RotatingFileHandler) for h in logger.handlers):
            file_handler = RotatingFileHandler(
                log_path,
                maxBytes=5 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            file_handler.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
            )
            logger.addHandler(file_handler)
    except OSError:
        if not logger.handlers:
            logger.addHandler(logging.NullHandler())

    return logger

