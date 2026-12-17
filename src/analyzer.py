"""사진·RAW·동영상 파일 스캔, 메타데이터 위임, 고속 지연 해시 중복 검사 및 정리 경로 생성을 수행하는 분석 모듈."""

import hashlib
import os
import re
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Callable

from src.cache import AnalysisCache
from src.config import AppConfig
from src.metadata import (  # 하위 호환성 재노출
    EXIF_DATE_TAG_IDS,
    MAX_UNIX_TS_SEC,
    MIN_UNIX_TS_SEC,
    QT_EPOCH_OFFSET,
    build_target_filename,
    extract_date_from_filename,
    extract_photo_date,
    extract_raw_exif_date,
    extract_raw_preview_bytes,
    extract_unix_timestamp_from_stem,
    extract_video_date,
)
from src.models import PhotoItem

# 대용량 파일(50MB 이상) 해시 계산 시 전체 디스크 읽기로 인한 멈춤 방지를 위한 기준 크기
LARGE_FILE_THRESHOLD = 50 * 1024 * 1024  # 50 MB
SAMPLE_CHUNK_SIZE = 1024 * 1024  # 1 MB

# Live Photo (.heic/.heif/.jpg/.jpeg + .mov) 매칭 기준
_LIVE_PHOTO_STILL_EXTS = {".heic", ".heif", ".jpg", ".jpeg"}
_LIVE_PHOTO_MAX_MOV_BYTES = 25 * 1024 * 1024  # 25 MB

# 동일 폴더 내 기존 날짜 폴더(YYYY, YYYY-MM, YYYY-MM-DD, YYYY_MM_DD) 판별 패턴
_DATE_DIR_PATTERN = re.compile(r"^\d{4}(?:[-_]\d{2}(?:[-_]\d{2})?)?$")


def compute_sha256(file_path: Path, chunk_size: int = 262144) -> str:
    """파일의 SHA-256 해시값을 계산한다.

    50MB 이하의 일반 사진/짧은 영상은 전체 SHA-256을 계산하고,
    50MB 초과의 대용량 동영상은 앞/중간/끝 1MB씩 샘플링하여 컴퓨터 멈춤 없이 즉시 비교한다.
    """
    file_size = file_path.stat().st_size
    hasher = hashlib.sha256()

    with open(file_path, "rb") as f:
        if file_size <= LARGE_FILE_THRESHOLD:
            while chunk := f.read(chunk_size):
                hasher.update(chunk)
        else:
            # 대용량 동영상 고속 지문(Fingerprint): 파일 크기 + 시작 1MB + 중앙 1MB + 끝 1MB
            hasher.update(struct.pack(">Q", file_size))
            hasher.update(f.read(SAMPLE_CHUNK_SIZE))
            f.seek(file_size // 2)
            hasher.update(f.read(SAMPLE_CHUNK_SIZE))
            f.seek(max(0, file_size - SAMPLE_CHUNK_SIZE))
            hasher.update(f.read(SAMPLE_CHUNK_SIZE))

    return hasher.hexdigest()


class _LazyHashIndex:
    """파일 크기(file_size)가 동일한 경우에만 지연(Lazy) 해시를 계산하여
    대량 사진·동영상 분석 시 디스크 I/O 병목과 컴퓨터 멈춤 현상을 방지하는 인덱스 클래스.
    """

    def __init__(self) -> None:
        self._first_file_by_size: dict[int, Path] = {}
        self._hashes_by_size: dict[int, dict[str, Path]] = {}
        self._path_hash_cache: dict[Path, str] = {}

    def preload_hash(self, path: Path, sha256_hash: str) -> None:
        """캐시에서 복원된 SHA-256 해시를 해시 캐시에 사전 등록한다."""
        if sha256_hash:
            self._path_hash_cache[path] = sha256_hash

    def get_or_compute_hash(self, path: Path) -> str:
        """지정된 파일의 SHA-256 해시를 반환한다 (캐시 히트 시 재계산 생략)."""
        if path not in self._path_hash_cache:
            self._path_hash_cache[path] = compute_sha256(path)
        return self._path_hash_cache[path]

    def register_existing_file(self, path: Path, size: int) -> None:
        """대상 폴더에 이미 존재하는 파일의 크기만 먼저 빠르게 등록한다."""
        if size not in self._first_file_by_size and size not in self._hashes_by_size:
            self._first_file_by_size[size] = path
            return

        if size in self._first_file_by_size:
            first_path = self._first_file_by_size.pop(size)
            try:
                first_hash = self.get_or_compute_hash(first_path)
                self._hashes_by_size[size] = {first_hash: first_path}
            except OSError:
                self._hashes_by_size[size] = {}

        try:
            curr_hash = self.get_or_compute_hash(path)
            self._hashes_by_size[size].setdefault(curr_hash, path)
        except OSError:
            pass

    def check_and_register(self, path: Path, size: int) -> tuple[bool, Path | None, str]:
        """후보 미디어 파일이 중복인지 판별하고 등록한다."""
        if size not in self._first_file_by_size and size not in self._hashes_by_size:
            self._first_file_by_size[size] = path
            return False, None, f"size:{size} (고유 크기)"

        if size in self._first_file_by_size:
            if self._first_file_by_size[size] == path:
                return False, None, f"size:{size} (고유 크기)"
            first_path = self._first_file_by_size.pop(size)
            self._hashes_by_size[size] = {}
            if first_path != path and first_path.exists():
                try:
                    first_hash = self.get_or_compute_hash(first_path)
                    self._hashes_by_size[size][first_hash] = first_path
                except OSError:
                    pass

        curr_hash = self.get_or_compute_hash(path)
        size_bucket = self._hashes_by_size.setdefault(size, {})

        if curr_hash in size_bucket and size_bucket[curr_hash] != path:
            return True, size_bucket[curr_hash], curr_hash

        size_bucket[curr_hash] = path
        return False, None, curr_hash


def _index_existing_target_files(
    target_root: Path,
    hash_index: _LazyHashIndex,
    supported_extensions: set[str] | tuple[str, ...],
    cancel_check: Callable[[], bool] | None = None,
) -> None:
    """대상 폴더에 이미 존재하는 사진·동영상들의 파일 크기(stat)만 빠르게 스캔하여 인덱스에 등록한다."""
    if not target_root.exists():
        return

    for root, _, files in os.walk(target_root):
        if cancel_check and cancel_check():
            return
        for fname in files:
            ext = os.path.splitext(fname)[1].lower()
            if ext in supported_extensions:
                fpath = (Path(root) / fname).resolve()
                try:
                    size = fpath.stat().st_size
                    hash_index.register_existing_file(fpath, size)
                except OSError:
                    continue


def _pair_companions(
    candidate_files: list[Path],
    include_videos: bool,
) -> tuple[list[Path], dict[Path, list[Path]]]:
    """같은 폴더 내 Live Photo(.heic/.jpg + .mov)와 사이드카(.xmp/.aae/.thm/.dop)를 주 파일에 매칭한다."""
    if not candidate_files:
        return candidate_files, {}

    by_dir: dict[Path, list[Path]] = {}
    for fpath in candidate_files:
        by_dir.setdefault(fpath.parent, []).append(fpath)

    removed_movs: set[Path] = set()
    companions_by_owner: dict[Path, list[Path]] = {}
    sidecar_exts = set(AppConfig.SUPPORTED_SIDECAR_EXTENSIONS)
    raw_exts = set(AppConfig.SUPPORTED_RAW_EXTENSIONS)

    for dir_path, files_in_dir in by_dir.items():
        if include_videos:
            stills_by_stem: dict[str, Path] = {}
            for f in files_in_dir:
                if f.suffix.lower() in _LIVE_PHOTO_STILL_EXTS:
                    stills_by_stem.setdefault(f.stem.lower(), f)

            for f in files_in_dir:
                if f.suffix.lower() == ".mov":
                    owner = stills_by_stem.get(f.stem.lower())
                    if owner is not None:
                        try:
                            if f.stat().st_size <= _LIVE_PHOTO_MAX_MOV_BYTES:
                                removed_movs.add(f)
                                companions_by_owner.setdefault(owner, []).append(f)
                        except OSError:
                            continue

        active_files = [f for f in files_in_dir if f not in removed_movs]
        by_lower_name: dict[str, Path] = {f.name.lower(): f for f in active_files}
        owners_by_stem: dict[str, list[Path]] = {}
        for f in active_files:
            owners_by_stem.setdefault(f.stem.lower(), []).append(f)

        try:
            with os.scandir(dir_path) as it:
                sidecar_entries = sorted(
                    Path(e.path).resolve()
                    for e in it
                    if e.is_file() and os.path.splitext(e.name)[1].lower() in sidecar_exts
                )
        except OSError:
            sidecar_entries = []

        for sc in sidecar_entries:
            stem_lower = sc.stem.lower()
            matched_owner = by_lower_name.get(stem_lower)
            if matched_owner is None:
                candidates = owners_by_stem.get(stem_lower, [])
                if candidates:
                    def _owner_priority(p: Path) -> tuple[int, str]:
                        ext = p.suffix.lower()
                        if ext in raw_exts:
                            return (0, p.name.lower())
                        if ext not in AppConfig.SUPPORTED_VIDEO_EXTENSIONS:
                            return (1, p.name.lower())
                        return (2, p.name.lower())

                    matched_owner = min(candidates, key=_owner_priority)

            if matched_owner is not None:
                companions_by_owner.setdefault(matched_owner, []).append(sc)

    filtered_candidates = [f for f in candidate_files if f not in removed_movs]
    return filtered_candidates, companions_by_owner


def _resolve_companion_target(
    owner_src: Path,
    owner_dst: Path,
    companion_src: Path,
    dest_folder: Path,
    reserved_targets: set[Path],
) -> Path:
    """주 파일의 최종 대상 이름(충돌 접미사 반영)에 맞춰 동반 파일의 대상 경로를 결정한다."""
    if companion_src.stem.lower() == owner_src.name.lower():
        base_name = f"{owner_dst.name}{companion_src.suffix}"
        base_stem = owner_dst.name
    else:
        base_name = f"{owner_dst.stem}{companion_src.suffix}"
        base_stem = owner_dst.stem

    dst = dest_folder / base_name
    counter = 1
    while dst in reserved_targets or (
        dst.exists() and dst.resolve() != companion_src.resolve()
    ):
        dst = dest_folder / f"{base_stem}_{counter}{companion_src.suffix}"
        counter += 1
    reserved_targets.add(dst)
    return dst


def _resolve_unique_dest_path(
    base_target_path: Path,
    source_path: Path,
    dest_folder: Path,
    reserved_targets: set[Path],
) -> Path:
    """예약된 경로 및 기존 파일과의 충돌을 피해 고유한 대상 파일 경로를 생성한다."""
    dest_path = base_target_path
    counter = 1
    while dest_path in reserved_targets or (
        dest_path.exists() and dest_path.resolve() != source_path.resolve()
    ):
        dest_path = (
            dest_folder / f"{base_target_path.stem}_{counter}{base_target_path.suffix}"
        )
        counter += 1
    reserved_targets.add(dest_path)
    return dest_path


def analyze_folder(
    source_dir: Path,
    target_dir: Path,
    date_format: str = AppConfig.DEFAULT_DATE_FORMAT,
    recursive: bool = False,
    include_videos: bool = True,
    include_raw: bool = True,
    include_sidecars: bool = True,
    append_timestamp_date: bool = AppConfig.DEFAULT_APPEND_TIMESTAMP_SUFFIX,
    duplicate_policy: str = "skip",  # "skip" 또는 "isolate"
    filename_template: str = "original",  # "original", "datetime_prefix", "date_prefix"
    separate_media_folders: bool = False,
    use_cache: bool = True,
    cache_db_path: Path | None = None,
    max_workers: int | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> list[PhotoItem]:
    """지정된 폴더의 사진·RAW·동영상을 고속 분석하여 촬영일 추출, 대상 경로 생성, 중복 검사 및 동반 파일 매칭을 수행한다."""
    source_dir = source_dir.resolve()
    target_dir = target_dir.resolve()
    dup_policy = duplicate_policy.lower()
    if dup_policy not in ("skip", "isolate"):
        dup_policy = "skip"

    base_supported = (
        set(AppConfig.SUPPORTED_EXTENSIONS)
        if include_videos
        else set(AppConfig.SUPPORTED_IMAGE_EXTENSIONS)
    )
    supported = base_supported | (set(AppConfig.SUPPORTED_RAW_EXTENSIONS) if include_raw else set())

    # 1. 스캔 대상 미디어 파일 수집 (대상 폴더 하위 및 기존 _duplicates 격리 폴더 제외)
    target_inside_source = target_dir != source_dir and target_dir.is_relative_to(source_dir)
    duplicates_root = (target_dir / "_duplicates").resolve()
    candidate_files: list[Path] = []
    if recursive:
        for root, dirs, files in os.walk(source_dir, topdown=True):
            if cancel_check and cancel_check():
                return []
            root_path = Path(root).resolve()
            if root_path.is_relative_to(duplicates_root):
                dirs[:] = []
                continue
            if target_inside_source and root_path.is_relative_to(target_dir):
                dirs[:] = []
                continue
            filtered_dirs = []
            for d in sorted(dirs):
                child = (root_path / d).resolve()
                if child.is_relative_to(duplicates_root):
                    continue
                if target_inside_source and child.is_relative_to(target_dir):
                    continue
                filtered_dirs.append(d)
            dirs[:] = filtered_dirs
            for fname in sorted(files):
                if os.path.splitext(fname)[1].lower() in supported:
                    candidate_files.append(root_path / fname)
    else:
        if source_dir.exists():
            with os.scandir(source_dir) as it:
                entries = [
                    Path(e.path).resolve()
                    for e in it
                    if e.is_file() and os.path.splitext(e.name)[1].lower() in supported
                ]
            candidate_files = sorted(entries)

    if len(candidate_files) == 0:
        return []

    # 1-1. Live Photo 및 사이드카(.xmp/.aae/.thm/.dop) 동반 파일 페어링
    companions_by_owner: dict[Path, list[Path]] = {}
    if include_sidecars:
        candidate_files, companions_by_owner = _pair_companions(
            candidate_files, include_videos=include_videos
        )

    total = len(candidate_files)
    if total == 0:
        return []

    items: list[PhotoItem] = []
    hash_index = _LazyHashIndex()

    # 2. 대상 폴더 내 기존 미디어 파일 크기 인덱싱
    if target_dir.exists() and target_dir != source_dir:
        _index_existing_target_files(target_dir, hash_index, supported, cancel_check)
    elif target_dir.exists() and target_dir == source_dir:
        for sub in sorted(target_dir.iterdir()):
            if sub.is_dir() and _DATE_DIR_PATTERN.match(sub.name):
                _index_existing_target_files(sub, hash_index, supported, cancel_check)

    # 3. 메타데이터 병렬 추출 + 로컬 캐시 조회 (결정론적 정렬 순서 보존)
    cache: AnalysisCache | None = AnalysisCache(db_path=cache_db_path) if use_cache else None
    cached_map = cache.load_entries(candidate_files) if cache is not None else {}

    def _extract_file_meta(
        fpath: Path,
    ) -> tuple[Path, int, int, datetime, str, str | None, bool] | None:
        if cancel_check and cancel_check():
            return None
        try:
            st = fpath.stat()
        except OSError:
            return None

        file_size = st.st_size
        mtime_ns = st.st_mtime_ns
        cached = cached_map.get(str(fpath))
        if cached is not None:
            c_size, c_mtime_ns, c_taken_ts, c_source, c_hash = cached
            if c_size == file_size and c_mtime_ns == mtime_ns:
                return (
                    fpath,
                    file_size,
                    mtime_ns,
                    datetime.fromtimestamp(c_taken_ts),
                    c_source,
                    c_hash,
                    True,
                )

        try:
            taken_date, date_source = extract_photo_date(fpath, mtime=st.st_mtime)
        except OSError:
            return None
        return (fpath, file_size, mtime_ns, taken_date, date_source, None, False)

    extracted_records: list[tuple[Path, int, int, datetime, str, str | None, bool]] = []
    if total >= 4:
        workers = max_workers or min(8, max(2, os.cpu_count() or 4))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(_extract_file_meta, f) for f in candidate_files]
            last_emit_time = 0.0
            for idx, fut in enumerate(futures, start=1):
                if cancel_check and cancel_check():
                    for pending in futures[idx - 1 :]:
                        pending.cancel()
                    break
                res = fut.result()
                now = time.monotonic()
                if progress_callback and (
                    idx == 1 or idx == total or (now - last_emit_time) >= 0.04
                ):
                    progress_callback(idx, total, candidate_files[idx - 1].name)
                    last_emit_time = now
                if res is not None:
                    extracted_records.append(res)
    else:
        last_emit_time = 0.0
        for idx, fpath in enumerate(candidate_files, start=1):
            if cancel_check and cancel_check():
                break
            now = time.monotonic()
            if progress_callback and (
                idx == 1 or idx == total or (now - last_emit_time) >= 0.04
            ):
                progress_callback(idx, total, fpath.name)
                last_emit_time = now
            res = _extract_file_meta(fpath)
            if res is not None:
                extracted_records.append(res)

    # 4. 결정론적 순서로 중복 검사 및 대상 경로 배정
    reserved_targets: set[Path] = set()
    meta_by_path: dict[Path, tuple[int, int, datetime, str, str | None, bool]] = {}

    for fpath, file_size, mtime_ns, taken_date, date_source, cached_hash, from_cache in extracted_records:
        if cancel_check and cancel_check():
            break

        if cached_hash:
            hash_index.preload_hash(fpath, cached_hash)
        meta_by_path[fpath] = (file_size, mtime_ns, taken_date, date_source, cached_hash, from_cache)

        try:
            is_duplicate, duplicate_of, hash_or_id = hash_index.check_and_register(
                fpath, file_size
            )
        except OSError:
            continue

        rel_dir_str = taken_date.strftime(date_format).replace("\\", "/")
        if separate_media_folders:
            ext_lower = fpath.suffix.lower()
            if ext_lower in AppConfig.SUPPORTED_VIDEO_EXTENSIONS:
                media_sub = "Videos"
            elif ext_lower in AppConfig.SUPPORTED_RAW_EXTENSIONS:
                media_sub = "RAW"
            else:
                media_sub = "Photos"
            rel_dir_str = f"{rel_dir_str}/{media_sub}" if rel_dir_str else media_sub

        dest_folder = target_dir / Path(rel_dir_str)
        target_fname, _ = build_target_filename(
            fpath,
            append_timestamp_date=append_timestamp_date,
            taken_date=taken_date,
            filename_template=filename_template,
        )
        base_target_path = dest_folder / target_fname
        dest_path = base_target_path
        is_already_sorted = (not is_duplicate) and (
            base_target_path.resolve() == fpath.resolve()
        )

        if is_already_sorted:
            reserved_targets.add(dest_path)
            status_text = "이미 정리됨"
            selected = False
        elif not is_duplicate:
            counter = 1
            while dest_path in reserved_targets or (
                dest_path.exists() and dest_path.resolve() != fpath.resolve()
            ):
                if dest_path.exists():
                    try:
                        if dest_path.stat().st_size == file_size:
                            src_hash = hash_index.get_or_compute_hash(fpath)
                            dst_hash = hash_index.get_or_compute_hash(dest_path)
                            if src_hash == dst_hash:
                                is_duplicate = True
                                duplicate_of = dest_path
                                hash_or_id = src_hash
                                break
                    except OSError:
                        pass
                dest_path = (
                    dest_folder
                    / f"{base_target_path.stem}_{counter}{base_target_path.suffix}"
                )
                counter += 1

            if not is_duplicate:
                reserved_targets.add(dest_path)
                status_text = "정리 대상"
                selected = True

        if is_duplicate:
            if dup_policy == "isolate":
                rel_dir_str = f"_duplicates/{rel_dir_str}" if rel_dir_str else "_duplicates"
                dest_folder = target_dir / Path(rel_dir_str)
                dest_path = _resolve_unique_dest_path(
                    dest_folder / target_fname,
                    fpath,
                    dest_folder,
                    reserved_targets,
                )
                status_text = (
                    f"중복 (격리 예정: {duplicate_of.name})"
                    if duplicate_of
                    else "중복 (격리 예정)"
                )
                selected = True
            else:
                status_text = (
                    f"중복 (건너뜀: {duplicate_of.name})"
                    if duplicate_of
                    else "중복 (건너뜀)"
                )
                selected = False

        companion_files = companions_by_owner.get(fpath, [])
        companion_targets: list[Path] = []
        if companion_files and not is_already_sorted and (not is_duplicate or dup_policy == "isolate"):
            for comp_src in companion_files:
                companion_targets.append(
                    _resolve_companion_target(
                        owner_src=fpath,
                        owner_dst=dest_path,
                        companion_src=comp_src,
                        dest_folder=dest_folder,
                        reserved_targets=reserved_targets,
                    )
                )

        items.append(
            PhotoItem(
                source_path=fpath,
                file_size=file_size,
                taken_date=taken_date,
                date_source=date_source,
                sha256_hash=hash_or_id,
                target_rel_dir=rel_dir_str,
                target_path=dest_path,
                is_duplicate=is_duplicate,
                duplicate_of=duplicate_of,
                selected=selected,
                status_text=status_text,
                is_already_sorted=is_already_sorted,
                companion_files=companion_files,
                companion_targets=companion_targets,
            )
        )

    # 5. 신규 계산된 메타데이터 및 새로 산출된 SHA-256 해시를 로컬 캐시에 반영
    if cache is not None and meta_by_path:
        rows_to_upsert: list[tuple[str, int, int, float, str, str | None]] = []
        for fpath, (f_size, f_mtime_ns, t_dt, d_src, old_hash, from_cache) in meta_by_path.items():
            computed_hash = hash_index._path_hash_cache.get(fpath, old_hash)
            if (not from_cache) or (computed_hash and computed_hash != old_hash):
                rows_to_upsert.append(
                    (
                        str(fpath),
                        f_size,
                        f_mtime_ns,
                        t_dt.timestamp(),
                        d_src,
                        computed_hash,
                    )
                )
        cache.upsert_entries(rows_to_upsert)

    return items
