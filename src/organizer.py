"""날짜별(연도/월/일) 폴더 생성, 사진 복사/이동 실행 및 HistoryRepository 기반 이력/복구를 담당하는 모듈."""

import logging
import shutil
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable

from src.config import AppConfig
from src.db import HistoryRepository
from src.models import FileOperationRecord, PhotoItem, SortBatchRecord, UndoResult

logger = logging.getLogger(__name__)


class PhotoOrganizer:
    """사진 파일의 날짜별 정리(복사/이동)와 작업 이력 및 복구(Undo)를 관리하는 클래스."""

    def __init__(self, history_file: Path | None = None) -> None:
        """로컬 SQLite DB 저장소를 초기화한다."""
        self.db_path: Path = history_file or AppConfig.get_history_db_path()
        self.history_file: Path = self.db_path
        self.repo = HistoryRepository(self.db_path)

    def has_undoable_batch(self) -> bool:
        """취소(복구) 가능한 활성(ACTIVE/PARTIAL_UNDONE) 정리 작업 존재 여부를 확인한다."""
        return self.repo.has_undoable_batch()

    def get_batch_summaries(self) -> list[SortBatchRecord]:
        """이력 목록 표시용 배치 요약 정보를 최신순으로 경량 조회한다."""
        return self.repo.get_batch_summaries()

    def get_batch_operations(
        self, batch_id: str, only_unrestored: bool = False
    ) -> list[FileOperationRecord]:
        """지정된 배치 ID에 속한 개별 파일 작업 내역을 지연 조회한다."""
        return self.repo.get_batch_operations(batch_id, only_unrestored=only_unrestored)

    def get_batch_by_id(
        self, batch_id: str, only_unrestored: bool = False
    ) -> SortBatchRecord | None:
        """배치 ID로 단일 배치와 작업 내역을 조회한다."""
        return self.repo.get_batch_by_id(batch_id, only_unrestored=only_unrestored)

    def get_last_batch(self) -> SortBatchRecord | None:
        """가장 최근에 실행된 복구 가능(ACTIVE/PARTIAL_UNDONE) 배치를 조회한다."""
        return self.repo.get_last_undoable_batch()

    def get_all_batches(self) -> list[SortBatchRecord]:
        """취소된 작업을 포함하여 로컬 DB에 기록된 전체 정리 작업 이력을 최신순으로 반환한다."""
        return self.repo.get_all_batches()

    def export_history_csv(self, output_path: Path, batch_id: str | None = None) -> int:
        """작업 이력을 CSV 파일로 내보낸다."""
        return self.repo.export_csv(output_path, batch_id=batch_id)

    def prune_undone_history(self, keep_recent: int = 0) -> int:
        """복구 완료된(UNDONE) 배치 이력을 삭제하고 DB 용량을 최적화(VACUUM)한다."""
        return self.repo.prune_undone_batches(keep_recent=keep_recent)

    @staticmethod
    def check_disk_space(
        target_root: Path,
        items: list[PhotoItem],
        mode: str,
        source_root: Path,
    ) -> tuple[bool, int, int]:
        """정리 실행 전 대상 드라이브의 여유 공간을 사전 확인한다."""
        resolved_target = target_root.resolve()
        probe = resolved_target
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        if not probe.exists():
            probe = Path.cwd()

        free_bytes = shutil.disk_usage(probe).free
        same_drive = (
            source_root.resolve().anchor.lower() == resolved_target.anchor.lower()
        )
        if mode.lower() == "move" and same_drive:
            required_bytes = 0
        else:
            required_bytes = sum(it.file_size for it in items)
            for it in items:
                for comp in it.companion_files:
                    try:
                        if comp.exists():
                            required_bytes += comp.stat().st_size
                    except OSError:
                        continue

        return (free_bytes >= required_bytes), required_bytes, free_bytes

    @staticmethod
    def _cleanup_empty_source_subdirs(
        source_root: Path,
        candidate_dirs: set[Path],
    ) -> list[str]:
        """이동(move) 후 비어 있는 원본 하위 폴더를 깊은 경로 순으로 제거하고 삭제된 경로 목록을 반환한다."""
        resolved_root = source_root.resolve()
        dirs_to_check: set[Path] = set()
        for d in candidate_dirs:
            curr = d.resolve()
            while curr != resolved_root and curr.is_relative_to(resolved_root):
                dirs_to_check.add(curr)
                curr = curr.parent

        removed: list[str] = []
        for dpath in sorted(dirs_to_check, key=lambda p: len(p.parts), reverse=True):
            try:
                if dpath.exists() and dpath.is_dir() and not any(dpath.iterdir()):
                    dpath.rmdir()
                    removed.append(str(dpath))
            except OSError:
                continue
        return removed

    def organize_photos(
        self,
        items: list[PhotoItem],
        source_root: Path,
        target_root: Path,
        mode: str = "copy",
        skip_duplicates: bool = True,
        duplicate_policy: str = "skip",
        cleanup_empty_source_dirs: bool = False,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> SortBatchRecord:
        """분석된 사진 목록을 연도/월/일 폴더로 복사 또는 이동하고 로컬 SQLite DB에 이력을 기록한다."""
        mode = mode.lower()
        if mode not in ("copy", "move"):
            raise ValueError(f"지원하지 않는 정리 방식입니다: {mode}")

        dup_policy = duplicate_policy.lower()
        target_items = [
            item
            for item in items
            if item.selected
            and not item.is_already_sorted
            and not (skip_duplicates and dup_policy != "isolate" and item.is_duplicate)
        ]

        batch = SortBatchRecord(
            batch_id=uuid.uuid4().hex[:12],
            mode=mode,
            source_root=str(source_root.resolve()),
            target_root=str(target_root.resolve()),
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            status="ACTIVE",
        )

        total = len(target_items)
        newly_created_dirs: list[Path] = []
        touched_source_dirs: set[Path] = set()
        last_emit_time = 0.0

        try:
            for idx, item in enumerate(target_items, start=1):
                if cancel_check and cancel_check():
                    break

                now = time.monotonic()
                if progress_callback and (
                    idx == 1 or idx == total or (now - last_emit_time) >= 0.04
                ):
                    progress_callback(idx, total, item.file_name)
                    last_emit_time = now

                src_path = item.source_path.resolve()
                dst_path = item.target_path.resolve()

                if not src_path.exists():
                    item.status_text = "실패 (원본 없음)"
                    batch.failed_count += 1
                    batch.failed_details.append((str(src_path), "원본 파일이 존재하지 않습니다"))
                    continue

                if src_path == dst_path:
                    item.status_text = "이미 정리됨"
                    item.is_already_sorted = True
                    continue

                try:
                    dirs_to_create: list[Path] = []
                    curr = dst_path.parent
                    while not curr.exists() and curr != curr.parent:
                        dirs_to_create.append(curr)
                        curr = curr.parent

                    dst_path.parent.mkdir(parents=True, exist_ok=True)
                    for d in reversed(dirs_to_create):
                        if d not in newly_created_dirs:
                            newly_created_dirs.append(d)

                    final_dst = dst_path
                    counter = 1
                    while final_dst.exists():
                        final_dst = (
                            dst_path.parent / f"{dst_path.stem}_{counter}{dst_path.suffix}"
                        )
                        counter += 1

                    if mode == "copy":
                        shutil.copy2(src_path, final_dst)
                        item.status_text = "중복 격리(복사)" if item.is_duplicate else "복사 완료"
                    else:
                        shutil.move(str(src_path), str(final_dst))
                        touched_source_dirs.add(src_path.parent)
                        item.status_text = "중복 격리(이동)" if item.is_duplicate else "이동 완료"

                    item.target_path = final_dst
                    batch.operations.append(
                        FileOperationRecord(
                            source_path=str(src_path),
                            target_path=str(final_dst),
                            mode=mode,
                            timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        )
                    )

                    updated_comp_targets: list[Path] = []
                    for comp_src_raw, comp_dst_raw in zip(
                        item.companion_files, item.companion_targets
                    ):
                        comp_src = comp_src_raw.resolve()
                        comp_dst = comp_dst_raw.resolve()
                        if not comp_src.exists() or comp_src == comp_dst:
                            updated_comp_targets.append(comp_dst)
                            continue
                        try:
                            comp_dst.parent.mkdir(parents=True, exist_ok=True)
                            final_comp_dst = comp_dst
                            comp_counter = 1
                            while final_comp_dst.exists():
                                final_comp_dst = (
                                    comp_dst.parent
                                    / f"{comp_dst.stem}_{comp_counter}{comp_dst.suffix}"
                                )
                                comp_counter += 1

                            if mode == "copy":
                                shutil.copy2(comp_src, final_comp_dst)
                            else:
                                shutil.move(str(comp_src), str(final_comp_dst))
                                touched_source_dirs.add(comp_src.parent)

                            updated_comp_targets.append(final_comp_dst)
                            batch.operations.append(
                                FileOperationRecord(
                                    source_path=str(comp_src),
                                    target_path=str(final_comp_dst),
                                    mode=mode,
                                    timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                )
                            )
                        except OSError as comp_exc:
                            comp_reason = (
                                comp_exc.strerror
                                or str(comp_exc)
                                or type(comp_exc).__name__
                            )
                            logger.warning(
                                "동반 파일 정리 실패 (%s -> %s): %s",
                                comp_src,
                                comp_dst,
                                comp_exc,
                            )
                            batch.failed_count += 1
                            batch.failed_details.append((str(comp_src), comp_reason))
                            updated_comp_targets.append(comp_dst)
                    if updated_comp_targets:
                        item.companion_targets = updated_comp_targets
                except OSError as exc:
                    reason = exc.strerror or str(exc) or type(exc).__name__
                    logger.warning("파일 정리 실패 (%s -> %s): %s", src_path, dst_path, exc)
                    item.status_text = f"실패 ({reason})"
                    batch.failed_count += 1
                    batch.failed_details.append((str(src_path), reason))
        finally:
            if mode == "move" and cleanup_empty_source_dirs and touched_source_dirs:
                batch.removed_dirs = self._cleanup_empty_source_subdirs(
                    source_root, touched_source_dirs
                )
            batch.created_dirs = [str(d) for d in newly_created_dirs]
            if batch.operations:
                self.repo.insert_batch(batch)

        return batch

    def undo_batch_detailed(
        self,
        batch_id: str | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> UndoResult:
        """지정된 배치(또는 가장 최근의 복구 가능 배치)를 안전하게 취소·복구한다."""
        if batch_id is not None:
            target_batch = self.repo.get_batch_by_id(batch_id, only_unrestored=True)
            if target_batch is None or target_batch.status == "UNDONE":
                return UndoResult(
                    batch_id=batch_id,
                    restored_count=0,
                    failed_count=0,
                    skipped_conflict_count=0,
                    status="NONE",
                    message="선택한 배치는 이미 복구되었거나 복구할 작업이 없습니다.",
                )
        else:
            target_batch = self.repo.get_last_undoable_batch()
            if not target_batch:
                return UndoResult(
                    batch_id=None,
                    restored_count=0,
                    failed_count=0,
                    skipped_conflict_count=0,
                    status="NONE",
                    message="복구할 이전 정리 작업 이력이 없습니다.",
                )

        ops = target_batch.operations
        total = len(ops)
        restored_count = 0
        failed_count = 0
        skipped_conflict_count = 0
        failures: list[tuple[str, str]] = []
        restored_op_ids: list[int] = []
        last_emit_time = 0.0

        try:
            # 이동 시 삭제되었던 빈 원본 하위 폴더 선행 복원
            if target_batch.mode == "move" and target_batch.removed_dirs:
                for removed_dir in reversed(target_batch.removed_dirs):
                    try:
                        Path(removed_dir).mkdir(parents=True, exist_ok=True)
                    except OSError:
                        continue

            for idx, op in enumerate(reversed(ops), start=1):
                if cancel_check and cancel_check():
                    break

                src_path = Path(op.source_path)
                dst_path = Path(op.target_path)

                now = time.monotonic()
                if progress_callback and (
                    idx == 1 or idx == total or (now - last_emit_time) >= 0.04
                ):
                    progress_callback(idx, total, dst_path.name)
                    last_emit_time = now

                try:
                    if op.mode == "copy":
                        if dst_path.exists():
                            dst_path.unlink()
                            restored_count += 1
                        if op.op_id is not None:
                            restored_op_ids.append(op.op_id)
                    elif op.mode == "move":
                        if not dst_path.exists():
                            if src_path.exists():
                                if op.op_id is not None:
                                    restored_op_ids.append(op.op_id)
                            else:
                                failed_count += 1
                                failures.append(
                                    (str(dst_path), "복구할 대상 파일이 존재하지 않습니다")
                                )
                        elif src_path.exists() and src_path.resolve() != dst_path.resolve():
                            skipped_conflict_count += 1
                            failed_count += 1
                            failures.append(
                                (
                                    str(src_path),
                                    "원본 위치에 동일 이름 파일이 이미 존재하여 덮어쓰기를 방지함",
                                )
                            )
                        else:
                            src_path.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(dst_path), str(src_path))
                            restored_count += 1
                            if op.op_id is not None:
                                restored_op_ids.append(op.op_id)
                except OSError as exc:
                    reason = exc.strerror or str(exc) or type(exc).__name__
                    logger.warning("작업 복구 실패 (%s): %s", dst_path, exc)
                    failed_count += 1
                    failures.append((str(dst_path), reason))
        finally:
            self.repo.mark_operations_restored(restored_op_ids)

            sorted_dirs = sorted(
                (Path(p) for p in target_batch.created_dirs),
                key=lambda p: len(p.parts),
                reverse=True,
            )
            for dpath in sorted_dirs:
                try:
                    if dpath.exists() and dpath.is_dir() and not any(dpath.iterdir()):
                        dpath.rmdir()
                except OSError:
                    continue

            remaining_ops = self.repo.get_batch_operations(
                target_batch.batch_id, only_unrestored=True
            )
            if not remaining_ops:
                final_status = "UNDONE"
                self.repo.update_batch_undo_status(target_batch.batch_id, final_status)
            elif restored_op_ids or failed_count > 0:
                final_status = "PARTIAL_UNDONE"
                self.repo.update_batch_undo_status(target_batch.batch_id, final_status)
            else:
                final_status = target_batch.status

        mode_kr = "복사 삭제" if target_batch.mode == "copy" else "원래 위치로 이동 복원"
        if final_status == "UNDONE":
            message = (
                f"작업 취소 완료: 총 {restored_count}개 파일이 복구({mode_kr})되었으며 "
                f"로컬 DB에 복구 이력이 기록되었습니다."
            )
        else:
            message = (
                f"부분 복구 완료: {restored_count}개 복구, 실패/충돌 {failed_count}건 "
                f"(충돌 보호 {skipped_conflict_count}건). 남은 항목은 재시도로 복구할 수 있습니다."
            )

        return UndoResult(
            batch_id=target_batch.batch_id,
            restored_count=restored_count,
            failed_count=failed_count,
            skipped_conflict_count=skipped_conflict_count,
            status=final_status,
            message=message,
            failures=failures,
        )

    def undo_last_batch_detailed(
        self,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> UndoResult:
        """가장 최근의 복구 가능 배치를 안전하게 취소·복구한다."""
        return self.undo_batch_detailed(
            batch_id=None,
            progress_callback=progress_callback,
            cancel_check=cancel_check,
        )

    def undo_last_batch(
        self,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> tuple[int, str]:
        """가장 최근의 활성 정리 작업을 취소하여 이전 상태로 복구한다."""
        result = self.undo_last_batch_detailed(
            progress_callback=progress_callback,
            cancel_check=cancel_check,
        )
        return result.restored_count, result.message
