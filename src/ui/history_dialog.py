"""로컬 SQLite DB 작업 이력 조회, 검색/필터, 선택 배치 복구, CSV 내보내기 및 VACUUM 정리 다이얼로그."""

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from src.models import FileOperationRecord, SortBatchRecord
from src.organizer import PhotoOrganizer


class HistoryDialog(QDialog):
    """정리 배치 이력을 검색·필터링하고 선택 복구, CSV 내보내기 및 DB 최적화를 수행하는 다이얼로그."""

    restore_requested = Signal(str)  # batch_id

    def __init__(self, organizer: PhotoOrganizer, parent=None) -> None:
        super().__init__(parent)
        self.organizer = organizer
        self._all_batches: list[SortBatchRecord] = []
        self._filtered_batches: list[SortBatchRecord] = []
        self._ops_cache: dict[str, list[FileOperationRecord]] = {}

        self.setWindowTitle(f"작업 이력 조회 (로컬 SQLite DB: {self.organizer.db_path.name})")
        self.resize(960, 580)
        self._init_ui()
        self.reload_batches()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)

        self.info_lbl = QLabel("")
        self.info_lbl.setStyleSheet("font-weight: bold; color: #1f2937;")
        layout.addWidget(self.info_lbl)

        # 검색 및 상태 필터 바
        filter_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("🔍 배치 ID, 경로, 일시 검색...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._apply_filter)

        self.combo_status = QComboBox()
        self.combo_status.addItem("전체 이력", "ALL")
        self.combo_status.addItem("복구 가능 (ACTIVE / PARTIAL)", "UNDOABLE")
        self.combo_status.addItem("복구 완료됨 (UNDONE)", "UNDONE")
        self.combo_status.currentIndexChanged.connect(self._apply_filter)

        filter_row.addWidget(self.search_input, stretch=1)
        filter_row.addWidget(self.combo_status)
        layout.addLayout(filter_row)

        # 상단 배치 테이블
        self.batch_table = QTableWidget(0, 6)
        self.batch_table.setHorizontalHeaderLabels(
            ["배치 ID", "실행 일시", "정리 방식", "처리 파일 수", "상태", "복구(취소) 일시"]
        )
        self.batch_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.batch_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.batch_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.batch_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.batch_table.itemSelectionChanged.connect(self._on_batch_selected)
        layout.addWidget(self.batch_table, stretch=1)

        # 하단 개별 파일 작업 테이블
        self.ops_table = QTableWidget(0, 4)
        self.ops_table.setHorizontalHeaderLabels(
            ["원본 경로", "대상 경로", "처리 시각", "복구 상태"]
        )
        self.ops_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ops_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.ops_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.ops_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents
        )
        self.ops_table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.ResizeToContents
        )
        layout.addWidget(self.ops_table, stretch=1)

        # 하단 액션 바
        action_row = QHBoxLayout()
        self.btn_restore_selected = QPushButton("↩️ 선택 배치 복구")
        self.btn_restore_selected.setEnabled(False)
        self.btn_restore_selected.setStyleSheet(
            "QPushButton { background-color: #f59e0b; color: white; font-weight: bold; padding: 6px 14px; border-radius: 4px; }"
            "QPushButton:disabled { background-color: #d1d5db; color: #6b7280; }"
        )
        self.btn_restore_selected.clicked.connect(self._on_restore_clicked)

        self.btn_export_csv = QPushButton("📄 CSV 내보내기")
        self.btn_export_csv.clicked.connect(self._on_export_csv_clicked)

        self.btn_prune = QPushButton("🧹 복구 완료 이력 정리 (VACUUM)")
        self.btn_prune.clicked.connect(self._on_prune_clicked)

        self.btn_close = QPushButton("닫기")
        self.btn_close.clicked.connect(self.accept)

        action_row.addWidget(self.btn_restore_selected)
        action_row.addWidget(self.btn_export_csv)
        action_row.addWidget(self.btn_prune)
        action_row.addStretch(1)
        action_row.addWidget(self.btn_close)
        layout.addLayout(action_row)

    def reload_batches(self) -> None:
        """DB에서 배치 요약 목록을 다시 로드하고 필터를 적용한다."""
        self._all_batches = self.organizer.get_batch_summaries()
        self._ops_cache.clear()
        self.info_lbl.setText(
            f"• 로컬 DB 경로: {self.organizer.db_path}\n"
            f"• 총 기록된 배치 작업 수: {len(self._all_batches)}건 (상단 목록을 선택하면 하단에 개별 파일 이력이 표시됩니다)"
        )
        self._apply_filter()

    def _apply_filter(self) -> None:
        query = self.search_input.text().strip().lower()
        status_filter = str(self.combo_status.currentData() or "ALL")

        filtered: list[SortBatchRecord] = []
        for b in self._all_batches:
            if status_filter == "UNDOABLE" and b.status not in ("ACTIVE", "PARTIAL_UNDONE"):
                continue
            if status_filter == "UNDONE" and b.status != "UNDONE":
                continue
            if query:
                haystack = " ".join(
                    [b.batch_id, b.created_at, b.source_root, b.target_root, b.mode, b.status]
                ).lower()
                if query not in haystack:
                    continue
            filtered.append(b)

        self._filtered_batches = filtered
        self.batch_table.setRowCount(len(filtered))
        for row, b in enumerate(filtered):
            self.batch_table.setItem(row, 0, QTableWidgetItem(b.batch_id))
            self.batch_table.setItem(row, 1, QTableWidgetItem(b.created_at))
            mode_kr = "복사 (Copy)" if b.mode == "copy" else "이동 (Move)"
            self.batch_table.setItem(row, 2, QTableWidgetItem(mode_kr))
            self.batch_table.setItem(row, 3, QTableWidgetItem(f"{b.total_operations}장"))
            if b.status == "ACTIVE":
                status_kr = "정리 완료 (복구 가능)"
                status_color = QColor("#15803d")
            elif b.status == "PARTIAL_UNDONE":
                status_kr = "부분 복구됨 (재시도 가능)"
                status_color = QColor("#d97706")
            else:
                status_kr = "복구 완료됨 (UNDONE)"
                status_color = QColor("#6b7280")
            status_item = QTableWidgetItem(status_kr)
            status_item.setForeground(status_color)
            self.batch_table.setItem(row, 4, status_item)
            self.batch_table.setItem(row, 5, QTableWidgetItem(b.undone_at or "-"))

        if filtered:
            self.batch_table.selectRow(0)
        else:
            self.ops_table.setRowCount(0)
            self.btn_restore_selected.setEnabled(False)

    def _selected_batch(self) -> SortBatchRecord | None:
        sel = self.batch_table.selectionModel().selectedRows()
        if not sel:
            return None
        idx = sel[0].row()
        if 0 <= idx < len(self._filtered_batches):
            return self._filtered_batches[idx]
        return None

    def _on_batch_selected(self) -> None:
        batch = self._selected_batch()
        if batch is None:
            self.ops_table.setRowCount(0)
            self.btn_restore_selected.setEnabled(False)
            return

        self.btn_restore_selected.setEnabled(batch.status in ("ACTIVE", "PARTIAL_UNDONE"))
        b_id = batch.batch_id
        if b_id not in self._ops_cache:
            self._ops_cache[b_id] = self.organizer.get_batch_operations(b_id)
        ops = self._ops_cache[b_id]
        self.ops_table.setRowCount(len(ops))
        for r, op in enumerate(ops):
            self.ops_table.setItem(r, 0, QTableWidgetItem(op.source_path))
            self.ops_table.setItem(r, 1, QTableWidgetItem(op.target_path))
            self.ops_table.setItem(r, 2, QTableWidgetItem(op.timestamp))
            self.ops_table.setItem(
                r, 3, QTableWidgetItem("복구됨" if op.restored else "미복구")
            )

    def _on_restore_clicked(self) -> None:
        batch = self._selected_batch()
        if batch is None or batch.status not in ("ACTIVE", "PARTIAL_UNDONE"):
            return
        self.restore_requested.emit(batch.batch_id)
        self.accept()

    def _on_export_csv_clicked(self) -> None:
        default_name = str(self.organizer.db_path.parent / "sort_history_export.csv")
        file_path, _ = QFileDialog.getSaveFileName(
            self, "작업 이력 CSV 저장", default_name, "CSV Files (*.csv)"
        )
        if not file_path:
            return
        count = self.organizer.export_history_csv(Path(file_path))
        QMessageBox.information(
            self, "CSV 내보내기 완료", f"총 {count}건의 작업 이력을 저장했습니다:\n{file_path}"
        )

    def _on_prune_clicked(self) -> None:
        reply = QMessageBox.question(
            self,
            "복구 완료 이력 정리",
            "이미 복구 완료된(UNDONE) 과거 배치 이력을 DB에서 삭제하고 DB 크기를 최적화(VACUUM)할까요?\n"
            "(아직 복구하지 않은 ACTIVE/PARTIAL_UNDONE 이력은 보존됩니다.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        deleted = self.organizer.prune_undone_history(keep_recent=0)
        self.reload_batches()
        QMessageBox.information(
            self,
            "이력 정리 완료",
            f"복구 완료 이력 {deleted}건이 정리되었으며 DB 최적화(VACUUM)가 완료되었습니다.",
        )
