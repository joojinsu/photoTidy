"""PySide6 기반 윈도우 폴더 날짜별 사진 정리 메인 UI 모듈."""

import os
import subprocess
from pathlib import Path

from PySide6.QtCore import QModelIndex, QPoint, QSettings, Qt, QUrl
from PySide6.QtGui import (
    QCloseEvent,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.config import AppConfig
from src.models import PhotoItem, SortBatchRecord, UndoResult
from src.organizer import PhotoOrganizer
from src.ui.history_dialog import HistoryDialog
from src.ui.photo_model import PhotoFilterProxyModel, PhotoTableModel, PhotoTableView
from src.ui.thumbnail_loader import ThumbnailManager
from src.ui.workers import AnalyzeWorker, OrganizeWorker, UndoWorker


class MainWindow(QMainWindow):
    """윈도우 폴더 날짜별 사진 정리 메인 윈도우 클래스."""

    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self.setWindowTitle(f"{AppConfig.APP_TITLE} v{AppConfig.APP_VERSION}")
        self.resize(1220, 780)
        self.setAcceptDrops(True)

        if settings is not None:
            self._settings: QSettings | None = settings
        elif os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            self._settings = QSettings("PhotoTidy", "PhotoTidy")
        else:
            self._settings = None

        # 상태 데이터 및 작업 복구 매니저 초기화
        self.photo_items: list[PhotoItem] = []
        self.organizer = PhotoOrganizer()
        self.thumbnail_manager = ThumbnailManager(self)
        self.analyze_worker: AnalyzeWorker | None = None
        self.organize_worker: OrganizeWorker | None = None
        self.undo_worker: UndoWorker | None = None
        self._analysis_signature: tuple | None = None
        self._pending_analysis_signature: tuple | None = None
        self._last_normal_status: str = "준비 완료"

        self._init_ui()
        self._load_settings()
        self._update_undo_button_state()

    def _init_ui(self) -> None:
        """전체 UI 레이아웃 및 위젯을 초기화한다."""
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(14, 14, 14, 14)
        main_layout.setSpacing(10)

        # 1. 상단 폴더 선택 영역
        folder_group = QGroupBox("1. 폴더 선택 (사진이 저장된 원본 폴더 및 정리될 대상 폴더)")
        folder_layout = QVBoxLayout(folder_group)

        # 원본 폴더 행
        src_row = QHBoxLayout()
        src_label = QLabel("원본 폴더:")
        src_label.setFixedWidth(80)
        self.src_input = QLineEdit()
        self.src_input.setPlaceholderText("정리할 사진들이 저장된 폴더를 선택하세요...")
        self.src_input.textChanged.connect(self._on_source_path_changed)
        self.btn_browse_src = QPushButton("폴더 찾아보기...")
        self.btn_browse_src.clicked.connect(self._browse_source_folder)
        src_row.addWidget(src_label)
        src_row.addWidget(self.src_input, stretch=1)
        src_row.addWidget(self.btn_browse_src)

        # 대상 폴더 행
        dst_row = QHBoxLayout()
        dst_label = QLabel("대상 폴더:")
        dst_label.setFixedWidth(80)
        self.dst_input = QLineEdit()
        self.dst_input.setPlaceholderText(
            "날짜별(연도/월/일) 폴더가 생성될 경로 (비워두면 원본 폴더 내부에 생성)"
        )
        self.dst_input.textChanged.connect(self._on_analysis_option_changed)
        self.btn_browse_dst = QPushButton("대상 폴더 선택...")
        self.btn_browse_dst.clicked.connect(self._browse_target_folder)
        self.btn_open_target = QPushButton("📂 폴더 열기")
        self.btn_open_target.setToolTip("현재 지정된 대상 폴더를 Windows 탐색기에서 엽니다.")
        self.btn_open_target.clicked.connect(self._open_target_folder)
        dst_row.addWidget(dst_label)
        dst_row.addWidget(self.dst_input, stretch=1)
        dst_row.addWidget(self.btn_browse_dst)
        dst_row.addWidget(self.btn_open_target)

        folder_layout.addLayout(src_row)
        folder_layout.addLayout(dst_row)
        main_layout.addWidget(folder_group)

        # 2. 정리 옵션 설정 영역 (3행 구성: 기본 모드 / 미디어·메타데이터 / 고급 규칙)
        options_group = QGroupBox("2. 분석 및 정리 옵션")
        options_outer_layout = QVBoxLayout(options_group)
        options_row1 = QHBoxLayout()
        options_row2 = QHBoxLayout()
        options_row3 = QHBoxLayout()

        # 정리 방식: 복사 / 이동 선택
        mode_label = QLabel("정리 방식:")
        mode_label.setStyleSheet("font-weight: bold;")
        self.radio_copy = QRadioButton("복사 (안전 권장)")
        self.radio_move = QRadioButton("이동 (원본 이동)")
        if AppConfig.DEFAULT_SORT_MODE == "move":
            self.radio_move.setChecked(True)
        else:
            self.radio_copy.setChecked(True)

        # 날짜 폴더 구조 선택 (연도 / 월 / 일 기본)
        fmt_label = QLabel("날짜 폴더 구조:")
        fmt_label.setStyleSheet("font-weight: bold;")
        self.combo_date_format = QComboBox()
        self.combo_date_format.addItem("연도 / 월 / 일 (YYYY/MM/DD)", "%Y/%m/%d")
        self.combo_date_format.addItem("연도 / 월 (YYYY/MM)", "%Y/%m")
        self.combo_date_format.addItem("연도-월-일 단일폴더 (YYYY-MM-DD)", "%Y-%m-%d")
        self.combo_date_format.addItem("연도 / 연도-월-일 (YYYY/YYYY-MM-DD)", "%Y/%Y-%m-%d")
        self.combo_date_format.currentIndexChanged.connect(self._on_analysis_option_changed)

        # 파일명 규칙 선택
        tpl_label = QLabel("파일명 규칙:")
        tpl_label.setStyleSheet("font-weight: bold;")
        self.combo_filename_template = QComboBox()
        self.combo_filename_template.addItem("원본 파일명 유지", "original")
        self.combo_filename_template.addItem("일시 접두사 (YYYYMMDD_HHMMSS_)", "datetime_prefix")
        self.combo_filename_template.addItem("날짜 접두사 (YYYY-MM-DD_)", "date_prefix")
        self.combo_filename_template.currentIndexChanged.connect(self._on_analysis_option_changed)

        # 중복 검사, 동영상/RAW/사이드카 포함, 타임스탬프 접미사, 하위 폴더 스캔, 고급 규칙 체크박스
        self.chk_skip_duplicates = QCheckBox("중복 방지")
        self.chk_skip_duplicates.setToolTip("동일한 사진·동영상 파일을 자동 감지하여 건너뜁니다.")
        self.chk_skip_duplicates.setChecked(True)
        self.chk_skip_duplicates.toggled.connect(self._refresh_execute_button_state)

        self.chk_isolate_duplicates = QCheckBox("중복 _duplicates 격리")
        self.chk_isolate_duplicates.setToolTip(
            "중복 파일을 건너뛰지 않고 대상 폴더 아래 '_duplicates/날짜' 폴더로 분리 정리합니다."
        )
        self.chk_isolate_duplicates.setChecked(False)
        self.chk_isolate_duplicates.toggled.connect(self._on_analysis_option_changed)

        self.chk_separate_media = QCheckBox("사진/동영상/RAW 폴더 분리")
        self.chk_separate_media.setToolTip(
            "날짜 폴더 아래에 Photos / Videos / RAW 하위 폴더를 자동으로 분리합니다."
        )
        self.chk_separate_media.setChecked(False)
        self.chk_separate_media.toggled.connect(self._on_analysis_option_changed)

        self.chk_cleanup_empty_dirs = QCheckBox("이동 후 빈 원본 폴더 삭제")
        self.chk_cleanup_empty_dirs.setToolTip(
            "이동(Move) 정리 후 비어 있는 원본 하위 폴더를 정리합니다 (작업 취소 시 복원됨)."
        )
        self.chk_cleanup_empty_dirs.setChecked(False)

        self.chk_include_videos = QCheckBox("동영상 포함 (MP4, MOV, AVI 등)")
        self.chk_include_videos.setChecked(True)
        self.chk_include_videos.toggled.connect(self._on_analysis_option_changed)

        self.chk_include_raw = QCheckBox("RAW 포함 (CR3, NEF, ARW, DNG 등)")
        self.chk_include_raw.setChecked(True)
        self.chk_include_raw.toggled.connect(self._on_analysis_option_changed)

        self.chk_include_sidecars = QCheckBox("사이드카/Live Photo 동반 (.xmp, .aae, .mov)")
        self.chk_include_sidecars.setToolTip(
            "동일 파일명의 XMP/AAE/THM/DOP 사이드카 및 iPhone Live Photo 동영상을 함께 정리합니다."
        )
        self.chk_include_sidecars.setChecked(True)
        self.chk_include_sidecars.toggled.connect(self._on_analysis_option_changed)

        self.chk_append_ts_suffix = QCheckBox("타임스탬프 파일명 날짜 부착")
        self.chk_append_ts_suffix.setToolTip(
            "Unix Timestamp로 된 파일명 뒤에 '_YYYY-MM-DD' 날짜를 자동으로 덧붙입니다."
        )
        self.chk_append_ts_suffix.setChecked(AppConfig.DEFAULT_APPEND_TIMESTAMP_SUFFIX)
        self.chk_append_ts_suffix.toggled.connect(self._on_analysis_option_changed)

        self.chk_recursive = QCheckBox("하위 폴더 포함")
        self.chk_recursive.setChecked(False)
        self.chk_recursive.toggled.connect(self._on_analysis_option_changed)

        # 사진·동영상 분석(미리보기) 실행 버튼
        self.btn_analyze = QPushButton("🔍 사진·동영상 분석 및 미리보기")
        self.btn_analyze.setMinimumHeight(34)
        self.btn_analyze.setStyleSheet(
            "QPushButton { background-color: #2563eb; color: white; font-weight: bold; padding: 6px 14px; border-radius: 4px; }"
            "QPushButton:hover { background-color: #1d4ed8; }"
        )
        self.btn_analyze.clicked.connect(self.start_analysis)

        options_row1.addWidget(mode_label)
        options_row1.addWidget(self.radio_copy)
        options_row1.addWidget(self.radio_move)
        options_row1.addSpacing(12)
        options_row1.addWidget(fmt_label)
        options_row1.addWidget(self.combo_date_format)
        options_row1.addSpacing(12)
        options_row1.addWidget(tpl_label)
        options_row1.addWidget(self.combo_filename_template)
        options_row1.addStretch(1)
        options_row1.addWidget(self.btn_analyze)

        options_row2.addWidget(self.chk_include_videos)
        options_row2.addWidget(self.chk_include_raw)
        options_row2.addWidget(self.chk_include_sidecars)
        options_row2.addWidget(self.chk_append_ts_suffix)
        options_row2.addWidget(self.chk_recursive)
        options_row2.addStretch(1)

        options_row3.addWidget(self.chk_skip_duplicates)
        options_row3.addWidget(self.chk_isolate_duplicates)
        options_row3.addWidget(self.chk_separate_media)
        options_row3.addWidget(self.chk_cleanup_empty_dirs)
        options_row3.addStretch(1)

        options_outer_layout.addLayout(options_row1)
        options_outer_layout.addLayout(options_row2)
        options_outer_layout.addLayout(options_row3)
        main_layout.addWidget(options_group)

        # 3. 미리보기 영역 (좌측: 사진·동영상 분석 목록 테이블 / 우측: 선택한 미디어 미리보기 카드)
        preview_group = QGroupBox("3. 정리 전 사진·동영상 목록 확인 및 미리보기")
        preview_layout = QVBoxLayout(preview_group)

        # 요약 통계 바
        summary_row = QHBoxLayout()
        self.lbl_summary = QLabel(
            "폴더를 선택하고 [사진·동영상 분석 및 미리보기] 버튼을 눌러주세요. (지원: JPG, PNG, HEIC, MP4, MOV, AVI, MKV 등)"
        )
        self.lbl_summary.setStyleSheet("color: #374151; font-weight: bold;")
        self.btn_select_all = QPushButton("전체 선택")
        self.btn_select_all.clicked.connect(lambda: self._toggle_all_selections(True))
        self.btn_deselect_all = QPushButton("전체 해제")
        self.btn_deselect_all.clicked.connect(lambda: self._toggle_all_selections(False))
        summary_row.addWidget(self.lbl_summary, stretch=1)
        summary_row.addWidget(self.btn_select_all)
        summary_row.addWidget(self.btn_deselect_all)
        preview_layout.addLayout(summary_row)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        # 좌측 탭 뷰: (1) QTableView + 검색/필터 (2) 폴더 구조 시뮬레이션 트리
        self.view_tabs = QTabWidget()

        list_tab = QWidget()
        list_tab_layout = QVBoxLayout(list_tab)
        list_tab_layout.setContentsMargins(4, 6, 4, 4)
        list_tab_layout.setSpacing(6)

        # 실시간 검색 및 상태 필터 바
        filter_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("🔍 파일명 또는 예상 날짜 폴더 검색...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._on_search_or_filter_changed)

        self.combo_filter = QComboBox()
        self.combo_filter.addItem("전체 항목", "all")
        self.combo_filter.addItem("정리 대상만", "target")
        self.combo_filter.addItem("중복 파일만", "duplicate")
        self.combo_filter.addItem("메타데이터 없음 (수정일 폴백)", "no_meta")
        self.combo_filter.addItem("동영상만", "video")
        self.combo_filter.addItem("RAW 사진만", "raw")
        self.combo_filter.addItem("이미 정리됨", "already_sorted")
        self.combo_filter.currentIndexChanged.connect(self._on_search_or_filter_changed)

        self.lbl_filter_count = QLabel("표시: 0 / 0")
        self.lbl_filter_count.setStyleSheet("color: #4b5563; font-size: 12px;")

        filter_row.addWidget(self.search_input, stretch=1)
        filter_row.addWidget(self.combo_filter)
        filter_row.addWidget(self.lbl_filter_count)
        list_tab_layout.addLayout(filter_row)

        # 가상화 QTableView + QAbstractTableModel + QSortFilterProxyModel
        self.table_model = PhotoTableModel(self)
        self.proxy_model = PhotoFilterProxyModel(self)
        self.proxy_model.setSourceModel(self.table_model)

        self.table = PhotoTableView()
        self.table.setModel(self.proxy_model)
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.setColumnWidth(0, 48)
        self.table.setColumnWidth(2, 145)
        self.table.setColumnWidth(3, 95)
        self.table.setColumnWidth(5, 85)
        self.table.setColumnWidth(6, 170)
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self.table.horizontalHeader().setSectionResizeMode(
            4, QHeaderView.ResizeMode.Stretch
        )
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_context_menu)
        self.table.doubleClicked.connect(self._open_selected_file)
        self.table_model.selection_changed_by_user.connect(self._refresh_execute_button_state)
        self.table.selectionModel().selectionChanged.connect(self._on_table_selection_changed)

        list_tab_layout.addWidget(self.table, stretch=1)
        self.view_tabs.addTab(list_tab, "📋 파일 목록")

        # 탭 2: 정리 후 생성될 날짜 폴더 트리 시뮬레이션 뷰
        tree_tab = QWidget()
        tree_tab_layout = QVBoxLayout(tree_tab)
        tree_tab_layout.setContentsMargins(4, 6, 4, 4)
        self.folder_tree = QTreeWidget()
        self.folder_tree.setHeaderLabels(["예상 날짜 폴더 구조", "파일 수", "예상 용량"])
        self.folder_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.folder_tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.folder_tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        tree_tab_layout.addWidget(self.folder_tree)
        self.view_tabs.addTab(tree_tab, "🗂️ 폴더 구조 미리보기")

        self.splitter.addWidget(self.view_tabs)

        # 우측 이미지 썸네일 및 상세 메타데이터 패널
        detail_widget = QWidget()
        detail_layout = QVBoxLayout(detail_widget)
        detail_title = QLabel("사진 미리보기 및 상세 정보")
        detail_title.setFont(QFont("Malgun Gothic", 10, QFont.Weight.Bold))
        detail_title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lbl_image_preview = QLabel("목록에서 사진을 선택하면\n미리보기가 표시됩니다.")
        self.lbl_image_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_image_preview.setMinimumSize(260, 240)
        self.lbl_image_preview.setStyleSheet(
            "border: 1px solid #d1d5db; background-color: #f9fafb; color: #6b7280; border-radius: 6px;"
        )

        self.lbl_detail_info = QLabel("-")
        self.lbl_detail_info.setWordWrap(True)
        self.lbl_detail_info.setStyleSheet(
            "font-size: 12px; color: #1f2937; padding: 6px; background-color: #f3f4f6; border-radius: 4px;"
        )

        detail_layout.addWidget(detail_title)
        detail_layout.addWidget(self.lbl_image_preview, stretch=1)
        detail_layout.addWidget(self.lbl_detail_info)
        self.splitter.addWidget(detail_widget)
        self.splitter.setSizes([860, 320])

        preview_layout.addWidget(self.splitter, stretch=1)
        main_layout.addWidget(preview_group, stretch=1)

        # 4. 하단 진행률 및 실행 / 작업 취소(복구) 영역
        bottom_layout = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p% (%v / %m)")
        self.progress_bar.setMinimumWidth(300)

        self.lbl_status = QLabel("준비 완료")
        self.lbl_status.setStyleSheet("color: #4b5563;")

        self.btn_stop = QPushButton("⏹️ 작업 중단")
        self.btn_stop.setMinimumHeight(38)
        self.btn_stop.setEnabled(False)
        self.btn_stop.setStyleSheet(
            "QPushButton { background-color: #dc2626; color: white; font-weight: bold; padding: 8px 14px; border-radius: 4px; }"
            "QPushButton:disabled { background-color: #d1d5db; color: #6b7280; }"
            "QPushButton:hover:!disabled { background-color: #b91c1c; }"
        )
        self.btn_stop.clicked.connect(self.stop_active_worker)

        self.btn_history = QPushButton("📋 작업 이력 (DB)")
        self.btn_history.setMinimumHeight(38)
        self.btn_history.setStyleSheet(
            "QPushButton { background-color: #4b5563; color: white; font-weight: bold; padding: 8px 14px; border-radius: 4px; }"
            "QPushButton:hover { background-color: #374151; }"
        )
        self.btn_history.clicked.connect(self.show_history_dialog)

        self.btn_undo = QPushButton("↩️ 작업 취소 (이전 정리 복구)")
        self.btn_undo.setMinimumHeight(38)
        self.btn_undo.setStyleSheet(
            "QPushButton { background-color: #f59e0b; color: white; font-weight: bold; padding: 8px 16px; border-radius: 4px; }"
            "QPushButton:disabled { background-color: #d1d5db; color: #6b7280; }"
            "QPushButton:hover:!disabled { background-color: #d97706; }"
        )
        self.btn_undo.clicked.connect(self.undo_last_operation)

        self.btn_execute = QPushButton("🚀 날짜별 정리 시작")
        self.btn_execute.setMinimumHeight(38)
        self.btn_execute.setEnabled(False)
        self.btn_execute.setStyleSheet(
            "QPushButton { background-color: #16a34a; color: white; font-weight: bold; padding: 8px 20px; border-radius: 4px; }"
            "QPushButton:disabled { background-color: #d1d5db; color: #6b7280; }"
            "QPushButton:hover:!disabled { background-color: #15803d; }"
        )
        self.btn_execute.clicked.connect(self.start_organize)

        bottom_layout.addWidget(self.progress_bar)
        bottom_layout.addWidget(self.lbl_status, stretch=1)
        bottom_layout.addWidget(self.btn_stop)
        bottom_layout.addWidget(self.btn_history)
        bottom_layout.addWidget(self.btn_undo)
        bottom_layout.addWidget(self.btn_execute)
        main_layout.addLayout(bottom_layout)

    def _on_source_path_changed(self, text: str) -> None:
        """원본 폴더가 입력되었을 때 대상 폴더가 비어 있으면 동일 경로를 기본 제안한다."""
        if text.strip() and not self.dst_input.text().strip():
            self.dst_input.setPlaceholderText(f"기본값: {text.strip()} (원본 폴더 내 날짜별 정리)")
        self._on_analysis_option_changed()

    def _current_analysis_signature(self) -> tuple:
        """현재 UI에 설정된 분석 기준 시그니처를 반환한다."""
        src_text = self.src_input.text().strip()
        dst_text = self.dst_input.text().strip() or src_text
        date_format = str(self.combo_date_format.currentData() or AppConfig.DEFAULT_DATE_FORMAT)
        filename_template = str(self.combo_filename_template.currentData() or "original")
        dup_policy = "isolate" if self.chk_isolate_duplicates.isChecked() else "skip"
        return (
            src_text,
            dst_text,
            date_format,
            filename_template,
            dup_policy,
            self.chk_separate_media.isChecked(),
            self.chk_recursive.isChecked(),
            self.chk_include_videos.isChecked(),
            self.chk_include_raw.isChecked(),
            self.chk_include_sidecars.isChecked(),
            self.chk_append_ts_suffix.isChecked(),
        )

    def _is_analysis_stale(self) -> bool:
        """분석 이후 폴더 또는 분석 옵션이 변경되었는지 확인한다."""
        return (
            self._analysis_signature is not None
            and self._current_analysis_signature() != self._analysis_signature
        )

    def _on_analysis_option_changed(self) -> None:
        """분석 관련 폴더/옵션 변경 시 기존 분석 결과의 유효성을 점검하여 실행 버튼을 제어한다."""
        self._refresh_execute_button_state()
        if not self.photo_items:
            return
        if self._is_analysis_stale():
            self.lbl_status.setStyleSheet("color: #b45309; font-weight: bold;")
            self.lbl_status.setText("폴더 또는 분석 옵션이 변경되었습니다. 다시 분석해 주세요.")
        else:
            self.lbl_status.setStyleSheet("color: #4b5563;")
            self.lbl_status.setText(self._last_normal_status)

    def _refresh_execute_button_state(self) -> None:
        """선택된 정리 대상 유무 및 옵션 일치 여부에 따라 실행 버튼을 활성화한다."""
        if self._is_analysis_stale():
            self.btn_execute.setEnabled(False)
            return
        skip_dup = self.chk_skip_duplicates.isChecked()
        isolate_dup = self.chk_isolate_duplicates.isChecked()
        target_count = sum(
            1
            for item in self.photo_items
            if item.selected
            and not item.is_already_sorted
            and not (skip_dup and not isolate_dup and item.is_duplicate)
        )
        self.btn_execute.setEnabled(target_count > 0)

    def _set_busy_state(self, busy: bool) -> None:
        """백그라운드 작업 실행 중 충돌 방지를 위해 입력/옵션/버튼 상태를 일괄 제어한다."""
        enabled = not busy
        self.src_input.setEnabled(enabled)
        self.dst_input.setEnabled(enabled)
        self.btn_browse_src.setEnabled(enabled)
        self.btn_browse_dst.setEnabled(enabled)
        self.btn_open_target.setEnabled(enabled)
        self.radio_copy.setEnabled(enabled)
        self.radio_move.setEnabled(enabled)
        self.combo_date_format.setEnabled(enabled)
        self.combo_filename_template.setEnabled(enabled)
        self.chk_skip_duplicates.setEnabled(enabled)
        self.chk_isolate_duplicates.setEnabled(enabled)
        self.chk_separate_media.setEnabled(enabled)
        self.chk_cleanup_empty_dirs.setEnabled(enabled)
        self.chk_include_videos.setEnabled(enabled)
        self.chk_include_raw.setEnabled(enabled)
        self.chk_include_sidecars.setEnabled(enabled)
        self.chk_append_ts_suffix.setEnabled(enabled)
        self.chk_recursive.setEnabled(enabled)
        self.btn_analyze.setEnabled(enabled)
        self.btn_select_all.setEnabled(enabled)
        self.btn_deselect_all.setEnabled(enabled)
        self.btn_history.setEnabled(enabled)
        self.search_input.setEnabled(enabled)
        self.combo_filter.setEnabled(enabled)
        self.table.setEnabled(enabled)
        self.btn_stop.setEnabled(busy)

        if busy:
            self.btn_execute.setEnabled(False)
            self.btn_undo.setEnabled(False)
        else:
            self._update_undo_button_state()
            self._refresh_execute_button_state()

    def _browse_source_folder(self) -> None:
        """사진이 저장된 원본 폴더를 선택한다."""
        folder = QFileDialog.getExistingDirectory(
            self, "사진이 저장된 원본 폴더 선택", self.src_input.text() or str(Path.home())
        )
        if folder:
            self.src_input.setText(folder)
            if not self.dst_input.text().strip():
                self.dst_input.setText(folder)

    def _browse_target_folder(self) -> None:
        """정리된 사진이 저장될 대상 폴더를 선택한다."""
        folder = QFileDialog.getExistingDirectory(
            self, "날짜별 폴더를 생성할 대상 폴더 선택", self.dst_input.text() or self.src_input.text() or str(Path.home())
        )
        if folder:
            self.dst_input.setText(folder)

    def _get_resolved_dirs(self) -> tuple[Path, Path] | None:
        """입력된 원본 및 대상 폴더 경로의 유효성을 검사하고 반환한다."""
        src_text = self.src_input.text().strip()
        if not src_text:
            QMessageBox.warning(self, "폴더 미선택", "먼저 사진이 저장된 원본 폴더를 선택해 주세요.")
            return None

        src_dir = Path(src_text)
        if not src_dir.exists() or not src_dir.is_dir():
            QMessageBox.warning(self, "경로 오류", f"존재하지 않는 원본 폴더입니다:\n{src_dir}")
            return None

        dst_text = self.dst_input.text().strip()
        dst_dir = Path(dst_text) if dst_text else src_dir
        return src_dir, dst_dir

    def start_analysis(self) -> None:
        """선택된 폴더의 사진 분석 및 미리보기 생성을 시작한다."""
        dirs = self._get_resolved_dirs()
        if not dirs:
            return
        src_dir, dst_dir = dirs

        date_format = self.combo_date_format.currentData() or AppConfig.DEFAULT_DATE_FORMAT
        filename_template = str(self.combo_filename_template.currentData() or "original")
        dup_policy = "isolate" if self.chk_isolate_duplicates.isChecked() else "skip"
        separate_media = self.chk_separate_media.isChecked()
        recursive = self.chk_recursive.isChecked()
        include_videos = self.chk_include_videos.isChecked()
        include_raw = self.chk_include_raw.isChecked()
        include_sidecars = self.chk_include_sidecars.isChecked()
        append_ts_suffix = self.chk_append_ts_suffix.isChecked()

        self._pending_analysis_signature = self._current_analysis_signature()
        self._set_busy_state(True)
        self.progress_bar.setValue(0)
        self.lbl_status.setStyleSheet("color: #4b5563;")
        self.lbl_status.setText("사진·동영상 고속 분석 및 촬영일 추출 중...")

        self.analyze_worker = AnalyzeWorker(
            source_dir=src_dir,
            target_dir=dst_dir,
            date_format=date_format,
            recursive=recursive,
            include_videos=include_videos,
            include_raw=include_raw,
            include_sidecars=include_sidecars,
            append_timestamp_date=append_ts_suffix,
            duplicate_policy=dup_policy,
            filename_template=filename_template,
            separate_media_folders=separate_media,
        )
        self.analyze_worker.progress_changed.connect(self._on_worker_progress)
        self.analyze_worker.analysis_finished.connect(self._on_analysis_finished)
        self.analyze_worker.error_occurred.connect(self._on_worker_error)
        self.analyze_worker.finished.connect(self.analyze_worker.deleteLater)
        self.analyze_worker.start()

    def stop_active_worker(self) -> None:
        """진행 중인 백그라운드 분석, 정리 또는 복구 작업을 안전하게 중단한다."""
        if self.analyze_worker and self.analyze_worker.isRunning():
            self.analyze_worker.request_cancel()
            self.lbl_status.setText("분석 작업 중단 요청 중...")
        if self.organize_worker and self.organize_worker.isRunning():
            self.organize_worker.request_cancel()
            self.lbl_status.setText("정리 작업 중단 요청 중...")
        if self.undo_worker and self.undo_worker.isRunning():
            self.undo_worker.request_cancel()
            self.lbl_status.setText("작업 취소(복구) 중단 요청 중...")
        self.btn_stop.setEnabled(False)

    def _on_worker_progress(self, current: int, total: int, filename: str) -> None:
        """워커 스레드 진행 상황을 프로그레스바와 상태 라벨에 반영한다."""
        self.progress_bar.setMaximum(max(total, 1))
        self.progress_bar.setValue(current)
        self.lbl_status.setText(f"처리 중 ({current}/{total}): {filename}")

    def _on_worker_error(self, err_msg: str) -> None:
        """워커 에러 발생 시 사용자에게 알린다."""
        self.analyze_worker = None
        self.organize_worker = None
        self.undo_worker = None
        self._set_busy_state(False)
        self.lbl_status.setStyleSheet("color: #dc2626;")
        self.lbl_status.setText("오류 발생")
        QMessageBox.critical(self, "작업 중 오류 발생", f"처리 중 오류가 발생했습니다:\n{err_msg}")

    def _on_analysis_finished(self, items: list[PhotoItem]) -> None:
        """사진 및 동영상 분석 완료 후 미리보기 모델, 폴더 트리 및 요약 정보를 갱신한다."""
        self.analyze_worker = None
        self.photo_items = items
        self._analysis_signature = (
            self._pending_analysis_signature or self._current_analysis_signature()
        )
        self._pending_analysis_signature = None
        self.table_model.set_items(items)
        self._populate_folder_tree()
        self._update_filter_count()

        total = len(items)
        video_count = sum(1 for item in items if item.is_video)
        raw_count = sum(1 for item in items if item.is_raw)
        photo_count = total - video_count
        companion_count = sum(len(item.companion_files) for item in items)
        dup_count = sum(1 for item in items if item.is_duplicate)
        sorted_count = sum(1 for item in items if item.is_already_sorted)
        meta_count = sum(
            1
            for item in items
            if item.date_source
            in ("EXIF", "동영상 메타데이터", "파일명 날짜", "파일명 타임스탬프")
        )
        target_count = sum(1 for item in items if item.selected)

        raw_part = f", RAW {raw_count}장" if raw_count > 0 else ""
        comp_part = f", 동반 {companion_count}개" if companion_count > 0 else ""
        sorted_part = f" | 이미 정리됨: {sorted_count}개" if sorted_count > 0 else ""
        self.lbl_summary.setText(
            f"분석 결과: 총 {total}개 (사진 {photo_count}장{raw_part}, 동영상 {video_count}개{comp_part}) | "
            f"촬영일 추출: {meta_count}개 | 중복 감지: {dup_count}개{sorted_part} | 정리 예정: {target_count}개"
        )
        self._last_normal_status = f"분석 완료 (사진 {photo_count}장, 동영상 {video_count}개)"
        self.lbl_status.setStyleSheet("color: #4b5563;")
        self.lbl_status.setText(self._last_normal_status)
        self._set_busy_state(False)

    def _on_search_or_filter_changed(self) -> None:
        """검색어 또는 상태 필터 변경 시 프록시 모델을 즉시 갱신한다."""
        self.proxy_model.set_search_text(self.search_input.text())
        filter_mode = str(self.combo_filter.currentData() or "all")
        self.proxy_model.set_filter_mode(filter_mode)
        self._update_filter_count()

    def _update_filter_count(self) -> None:
        """현재 필터링되어 표시 중인 항목 수와 전체 항목 수를 표시한다."""
        self.lbl_filter_count.setText(
            f"표시: {self.proxy_model.rowCount()} / {len(self.photo_items)}"
        )

    def _populate_folder_tree(self) -> None:
        """분석 결과를 기반으로 예상 날짜 폴더 구조 트리(폴더별 파일 수·용량)를 구성한다."""
        self.folder_tree.clear()
        if not self.photo_items:
            return

        root_path_str = self.dst_input.text().strip() or self.src_input.text().strip() or "대상 폴더"
        root_node = QTreeWidgetItem(self.folder_tree, [root_path_str, "", ""])
        node_map: dict[tuple[str, ...], QTreeWidgetItem] = {}
        stats: dict[tuple[str, ...], list[int]] = {}  # [count, bytes]
        root_count = 0
        root_bytes = 0

        for item in self.photo_items:
            if item.is_duplicate or not item.selected:
                continue
            item_bytes = item.file_size
            for comp in item.companion_files:
                try:
                    if comp.exists():
                        item_bytes += comp.stat().st_size
                except OSError:
                    pass
            item_files = 1 + len(item.companion_files)

            root_count += item_files
            root_bytes += item_bytes

            parts = tuple(p for p in item.target_rel_dir.split("/") if p)
            for depth in range(1, len(parts) + 1):
                prefix = parts[:depth]
                if prefix not in stats:
                    stats[prefix] = [0, 0]
                stats[prefix][0] += item_files
                stats[prefix][1] += item_bytes

        def _fmt_size(num_bytes: int) -> str:
            if num_bytes >= 1024 * 1024 * 1024:
                return f"{num_bytes / (1024 * 1024 * 1024):,.2f} GB"
            if num_bytes >= 1024 * 1024:
                return f"{num_bytes / (1024 * 1024):,.1f} MB"
            return f"{num_bytes / 1024:,.1f} KB"

        root_node.setText(1, f"{root_count:,}개")
        root_node.setText(2, _fmt_size(root_bytes))

        for prefix in sorted(stats.keys()):
            parent_item = root_node if len(prefix) == 1 else node_map[prefix[:-1]]
            cnt, sz = stats[prefix]
            node = QTreeWidgetItem(
                parent_item,
                [prefix[-1], f"{cnt:,}개", _fmt_size(sz)],
            )
            node_map[prefix] = node

        root_node.setExpanded(True)
        for prefix, node in node_map.items():
            if len(prefix) <= 1:
                node.setExpanded(True)

    def _toggle_all_selections(self, select: bool) -> None:
        """현재 필터 화면에 표시된 항목들에 대해 전체 선택 또는 전체 해제를 수행한다."""
        skip_dup = self.chk_skip_duplicates.isChecked()
        visible = self.proxy_model.visible_items()
        for item in visible:
            if select and (item.is_already_sorted or (skip_dup and item.is_duplicate)):
                item.selected = False
            else:
                item.selected = select
        self.table_model.refresh_all()
        self._refresh_execute_button_state()
        self._populate_folder_tree()

    def _get_selected_photo_item(self) -> PhotoItem | None:
        """현재 테이블에서 선택된 단일 PhotoItem을 반환한다."""
        sel_model = self.table.selectionModel()
        if not sel_model:
            return None
        selected_rows = sel_model.selectedRows()
        if not selected_rows:
            return None
        return self.proxy_model.item_at_proxy_row(selected_rows[0].row())

    def _on_table_selection_changed(self) -> None:
        """테이블에서 선택된 사진의 비동기 썸네일과 상세 정보를 우측 패널에 표시한다."""
        item = self._get_selected_photo_item()
        if item is None:
            return

        companion_line = (
            f"\n• 동반 파일 ({len(item.companion_files)}개): "
            f"{', '.join(c.name for c in item.companion_files)}"
            if item.has_companions
            else ""
        )
        self.lbl_detail_info.setText(
            f"• 파일명: {item.file_name}\n"
            f"• 원본 경로: {item.source_path}\n"
            f"• 촬영 일시: {item.formatted_date} ({item.date_source})\n"
            f"• 생성될 폴더: {item.target_rel_dir}\n"
            f"• 대상 경로: {item.target_path}\n"
            f"• SHA-256 앞 16자리: {item.sha256_hash[:16]}...\n"
            f"• 상태: {item.status_text}{companion_line}"
        )

        # 동영상은 안내 카드, 사진/RAW는 LRU 캐시 + 백그라운드 스레드풀로 비동기 썸네일 표시
        if item.source_path.exists():
            if item.is_video:
                self.lbl_image_preview.setPixmap(QPixmap())
                size_mb = item.file_size / (1024 * 1024)
                self.lbl_image_preview.setText(
                    f"🎬 동영상 파일 미리보기\n\n"
                    f"파일명: {item.file_name}\n"
                    f"포맷: {item.extension.upper()}\n"
                    f"용량: {size_mb:,.2f} MB\n"
                    f"추출 촬영일: {item.formatted_date}\n"
                    f"({item.date_source})"
                )
            else:
                def _apply_preview(pixmap: QPixmap | None, target_item: PhotoItem = item) -> None:
                    if pixmap is not None and not pixmap.isNull():
                        self.lbl_image_preview.setPixmap(pixmap)
                    elif target_item.is_raw:
                        self.lbl_image_preview.setPixmap(QPixmap())
                        size_mb = target_item.file_size / (1024 * 1024)
                        self.lbl_image_preview.setText(
                            f"📷 RAW 파일 미리보기\n\n"
                            f"파일명: {target_item.file_name}\n"
                            f"포맷: {target_item.extension.upper()}\n"
                            f"용량: {size_mb:,.2f} MB\n"
                            f"추출 촬영일: {target_item.formatted_date}\n"
                            f"({target_item.date_source})"
                        )
                    else:
                        self.lbl_image_preview.setPixmap(QPixmap())
                        self.lbl_image_preview.setText("미리보기를 불러올 수 없는 이미지")

                served_immediately = self.thumbnail_manager.request_thumbnail(
                    item, _apply_preview
                )
                if not served_immediately:
                    self.lbl_image_preview.setPixmap(QPixmap())
                    self.lbl_image_preview.setText("썸네일 불러오는 중...")
        else:
            self.lbl_image_preview.setPixmap(QPixmap())
            self.lbl_image_preview.setText("원본 파일이 이동되었거나 존재하지 않습니다.")

    def _open_selected_file(self, _index: QModelIndex | None = None) -> None:
        """선택된 원본 파일을 Windows 기본 연결 프로그램으로 연다."""
        item = self._get_selected_photo_item()
        if item and item.source_path.exists() and hasattr(os, "startfile"):
            try:
                os.startfile(str(item.source_path))
            except OSError:
                pass

    def _reveal_in_explorer(self, path: Path) -> None:
        """지정한 파일 또는 폴더를 Windows 탐색기에서 연다."""
        if not path.exists():
            return
        if path.is_file():
            subprocess.Popen(["explorer", "/select,", str(path)])
        elif hasattr(os, "startfile"):
            os.startfile(str(path))

    def _open_target_folder(self) -> None:
        """현재 입력된 대상 폴더(또는 원본 폴더)를 탐색기에서 연다."""
        folder_text = self.dst_input.text().strip() or self.src_input.text().strip()
        if not folder_text:
            QMessageBox.information(self, "폴더 미선택", "열 수 있는 폴더 경로가 비어 있습니다.")
            return
        folder = Path(folder_text)
        if not folder.exists():
            QMessageBox.warning(self, "경로 없음", f"폴더가 아직 존재하지 않습니다:\n{folder}")
            return
        self._reveal_in_explorer(folder)

    def _show_table_context_menu(self, pos: QPoint) -> None:
        """목록 우클릭 시 파일 열기 / 탐색기 위치 열기 / 대상 경로 복사 메뉴를 표시한다."""
        index = self.table.indexAt(pos)
        if not index.isValid():
            return
        item = self.proxy_model.item_at_proxy_row(index.row())
        if item is None:
            return

        menu = QMenu(self)
        act_open = menu.addAction("기본 앱으로 열기")
        act_reveal = menu.addAction("탐색기에서 위치 열기")
        act_copy_dst = menu.addAction("예상 대상 경로 복사")

        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen == act_open:
            self._open_selected_file()
        elif chosen == act_reveal:
            self._reveal_in_explorer(item.source_path)
        elif chosen == act_copy_dst:
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(str(item.target_path))

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        """탐색기에서 폴더/파일을 끌어다 놓을 때 로컬 경로가 포함된 드래그를 허용한다."""
        mime = event.mimeData()
        if mime and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        """드롭된 폴더(또는 파일의 부모 폴더)를 원본 폴더 입력란에 자동 설정한다."""
        mime = event.mimeData()
        if mime and mime.hasUrls():
            for url in mime.urls():
                if not url.isLocalFile():
                    continue
                dropped = Path(url.toLocalFile())
                target_folder = dropped if dropped.is_dir() else dropped.parent
                if target_folder.exists() and target_folder.is_dir():
                    folder_str = str(target_folder)
                    self.src_input.setText(folder_str)
                    if not self.dst_input.text().strip():
                        self.dst_input.setText(folder_str)
                    self.lbl_status.setStyleSheet("color: #4b5563;")
                    self.lbl_status.setText(f"폴더 드롭됨: {folder_str}")
                    event.acceptProposedAction()
                    return
        super().dropEvent(event)

    def _load_settings(self) -> None:
        """저장된 QSettings에서 직전 폴더 경로, 옵션, 창 및 스플리터 상태를 복원한다."""
        if self._settings is None:
            return
        src = str(self._settings.value("last_source_dir", "") or "")
        dst = str(self._settings.value("last_target_dir", "") or "")
        if src and Path(src).exists():
            self.src_input.setText(src)
        if dst:
            self.dst_input.setText(dst)

        sort_mode = str(self._settings.value("sort_mode", AppConfig.DEFAULT_SORT_MODE) or "copy")
        if sort_mode == "move":
            self.radio_move.setChecked(True)
        else:
            self.radio_copy.setChecked(True)

        fmt = str(self._settings.value("date_format", AppConfig.DEFAULT_DATE_FORMAT) or "")
        idx = self.combo_date_format.findData(fmt)
        if idx >= 0:
            self.combo_date_format.setCurrentIndex(idx)

        tpl = str(self._settings.value("filename_template", "original") or "original")
        tpl_idx = self.combo_filename_template.findData(tpl)
        if tpl_idx >= 0:
            self.combo_filename_template.setCurrentIndex(tpl_idx)

        def _bool(key: str, default: bool) -> bool:
            val = self._settings.value(key, default)
            if isinstance(val, bool):
                return val
            return str(val).strip().lower() in ("1", "true", "yes", "on")

        self.chk_include_videos.setChecked(_bool("include_videos", True))
        self.chk_include_raw.setChecked(_bool("include_raw", True))
        self.chk_include_sidecars.setChecked(_bool("include_sidecars", True))
        self.chk_append_ts_suffix.setChecked(
            _bool("append_ts_suffix", AppConfig.DEFAULT_APPEND_TIMESTAMP_SUFFIX)
        )
        self.chk_skip_duplicates.setChecked(_bool("skip_duplicates", True))
        self.chk_isolate_duplicates.setChecked(_bool("isolate_duplicates", False))
        self.chk_separate_media.setChecked(_bool("separate_media", False))
        self.chk_cleanup_empty_dirs.setChecked(_bool("cleanup_empty_dirs", False))
        self.chk_recursive.setChecked(_bool("recursive", False))

        geometry = self._settings.value("window_geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        splitter_sizes = self._settings.value("splitter_sizes")
        if isinstance(splitter_sizes, list) and len(splitter_sizes) == 2:
            try:
                self.splitter.setSizes([int(splitter_sizes[0]), int(splitter_sizes[1])])
            except (TypeError, ValueError):
                pass

    def save_settings(self) -> None:
        """현재 UI 옵션 및 창 크기를 QSettings에 저장한다."""
        if self._settings is None:
            return
        self._settings.setValue("last_source_dir", self.src_input.text().strip())
        self._settings.setValue("last_target_dir", self.dst_input.text().strip())
        self._settings.setValue(
            "sort_mode", "copy" if self.radio_copy.isChecked() else "move"
        )
        self._settings.setValue(
            "date_format",
            str(self.combo_date_format.currentData() or AppConfig.DEFAULT_DATE_FORMAT),
        )
        self._settings.setValue(
            "filename_template",
            str(self.combo_filename_template.currentData() or "original"),
        )
        self._settings.setValue("include_videos", self.chk_include_videos.isChecked())
        self._settings.setValue("include_raw", self.chk_include_raw.isChecked())
        self._settings.setValue("include_sidecars", self.chk_include_sidecars.isChecked())
        self._settings.setValue("append_ts_suffix", self.chk_append_ts_suffix.isChecked())
        self._settings.setValue("skip_duplicates", self.chk_skip_duplicates.isChecked())
        self._settings.setValue("isolate_duplicates", self.chk_isolate_duplicates.isChecked())
        self._settings.setValue("separate_media", self.chk_separate_media.isChecked())
        self._settings.setValue("cleanup_empty_dirs", self.chk_cleanup_empty_dirs.isChecked())
        self._settings.setValue("recursive", self.chk_recursive.isChecked())
        self._settings.setValue("window_geometry", self.saveGeometry())
        self._settings.setValue("splitter_sizes", self.splitter.sizes())
        self._settings.sync()

    def start_organize(self) -> None:
        """선택된 사진들을 날짜별(연도/월/일) 폴더로 복사 또는 이동한다."""
        if self._is_analysis_stale():
            QMessageBox.warning(
                self,
                "재분석 필요",
                "폴더 또는 분석 옵션이 변경되었습니다.\n먼저 [사진·동영상 분석 및 미리보기]를 다시 실행해 주세요.",
            )
            return

        dirs = self._get_resolved_dirs()
        if not dirs:
            return
        src_dir, dst_dir = dirs

        mode = "copy" if self.radio_copy.isChecked() else "move"
        skip_dup = self.chk_skip_duplicates.isChecked()
        dup_policy = "isolate" if self.chk_isolate_duplicates.isChecked() else "skip"
        cleanup_empty = self.chk_cleanup_empty_dirs.isChecked()
        mode_kr = "복사" if mode == "copy" else "이동"

        target_items = [
            it
            for it in self.photo_items
            if it.selected
            and not it.is_already_sorted
            and not (skip_dup and dup_policy != "isolate" and it.is_duplicate)
        ]
        if not target_items:
            QMessageBox.information(
                self, "정리 대상 없음", "정리할 사진이 선택되지 않았거나 모두 중복/이미 정리된 파일입니다."
            )
            return

        has_space, required_bytes, free_bytes = self.organizer.check_disk_space(
            dst_dir, target_items, mode, src_dir
        )
        if not has_space:
            req_mb = required_bytes / (1024 * 1024)
            free_mb = free_bytes / (1024 * 1024)
            QMessageBox.warning(
                self,
                "디스크 공간 부족",
                f"대상 드라이브 여유 공간이 부족합니다.\n"
                f"• 필요 용량: {req_mb:,.1f} MB\n"
                f"• 사용 가능 용량: {free_mb:,.1f} MB",
            )
            return

        reply = QMessageBox.question(
            self,
            "날짜별 사진 정리 확인",
            f"총 {len(target_items)}장의 사진을 [{mode_kr}] 방식으로\n"
            f"대상 폴더({dst_dir}) 아래 연도/월/일 폴더로 정리하시겠습니까?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._set_busy_state(True)
        self.progress_bar.setValue(0)

        self.organize_worker = OrganizeWorker(
            organizer=self.organizer,
            items=self.photo_items,
            source_root=src_dir,
            target_root=dst_dir,
            mode=mode,
            skip_duplicates=skip_dup,
            duplicate_policy=dup_policy,
            cleanup_empty_source_dirs=cleanup_empty,
        )
        self.organize_worker.progress_changed.connect(self._on_worker_progress)
        self.organize_worker.organize_finished.connect(self._on_organize_finished)
        self.organize_worker.error_occurred.connect(self._on_worker_error)
        self.organize_worker.finished.connect(self.organize_worker.deleteLater)
        self.organize_worker.start()

    def _on_organize_finished(self, batch: SortBatchRecord) -> None:
        """날짜별 사진 정리가 완료되었을 때 UI를 갱신한다."""
        self.organize_worker = None
        self.table_model.refresh_all()
        self._populate_folder_tree()
        self._set_busy_state(False)

        count = len(batch.operations)
        mode_kr = "복사" if batch.mode == "copy" else "이동"
        if batch.failed_count > 0:
            self._last_normal_status = (
                f"정리 완료 (일부 실패): 성공 {count}장, 실패 {batch.failed_count}건 ({mode_kr})"
            )
            self.lbl_status.setStyleSheet("color: #b45309; font-weight: bold;")
            self.lbl_status.setText(self._last_normal_status)
            sample_failures = "\n".join(
                f"• {Path(path).name}: {reason}"
                for path, reason in batch.failed_details[:5]
            )
            QMessageBox.warning(
                self,
                "정리 완료 (일부 실패)",
                f"성공: {count}장 / 실패: {batch.failed_count}건 ({mode_kr})\n"
                f"성공한 작업 이력은 로컬 DB에 안전하게 저장되었습니다.\n\n"
                f"[실패 내역 일부]\n{sample_failures}",
            )
        else:
            self._last_normal_status = f"정리 완료: 총 {count}장 ({mode_kr})"
            self.lbl_status.setStyleSheet("color: #4b5563;")
            self.lbl_status.setText(self._last_normal_status)
            QMessageBox.information(
                self,
                "정리 완료",
                f"총 {count}장의 사진이 날짜별(연도/월/일) 폴더로 {mode_kr} 완료되었습니다.\n"
                f"잘못된 정리인 경우 하단의 [작업 취소] 버튼으로 즉시 복구할 수 있습니다.",
            )

    def undo_last_operation(self) -> None:
        """가장 최근의 정리 작업을 백그라운드 워커를 통해 취소하고 이전 상태로 복구한다."""
        self.undo_batch_operation(batch_id=None)

    def undo_batch_operation(self, batch_id: str | None = None) -> None:
        """지정된 배치(또는 가장 최근의 복구 가능 배치)를 백그라운드 워커를 통해 취소·복구한다."""
        target_batch = (
            self.organizer.get_batch_by_id(batch_id, only_unrestored=True)
            if batch_id is not None
            else self.organizer.get_last_batch()
        )
        if not target_batch or target_batch.status == "UNDONE":
            QMessageBox.information(self, "복구 이력 없음", "취소할 정리 작업 이력이 없습니다.")
            self._update_undo_button_state()
            return

        mode_kr = "복사본 삭제" if target_batch.mode == "copy" else "원래 폴더로 이동 복원"
        reply = QMessageBox.question(
            self,
            "작업 취소 (복구) 확인",
            f"정리 작업(배치 {target_batch.batch_id}, {target_batch.created_at}, 총 {target_batch.total_operations}장)을 취소하고\n"
            f"[{mode_kr}] 방식으로 원상 복구하시겠습니까?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._set_busy_state(True)
        self.progress_bar.setValue(0)
        self.lbl_status.setStyleSheet("color: #4b5563;")
        self.lbl_status.setText("이전 정리 작업 복구 중...")

        self.undo_worker = UndoWorker(organizer=self.organizer, batch_id=target_batch.batch_id)
        self.undo_worker.progress_changed.connect(self._on_worker_progress)
        self.undo_worker.undo_finished.connect(self._on_undo_finished)
        self.undo_worker.error_occurred.connect(self._on_worker_error)
        self.undo_worker.finished.connect(self.undo_worker.deleteLater)
        self.undo_worker.start()

    def _on_undo_finished(self, result: UndoResult) -> None:
        """비동기 작업 취소(복구)가 완료되었을 때 UI를 갱신한다."""
        self.undo_worker = None
        self._set_busy_state(False)
        self._last_normal_status = result.message
        self.lbl_status.setStyleSheet(
            "color: #b45309; font-weight: bold;"
            if result.failed_count > 0
            else "color: #4b5563;"
        )
        self.lbl_status.setText(result.message)

        if result.failed_count > 0:
            sample_failures = "\n".join(
                f"• {Path(path).name}: {reason}"
                for path, reason in result.failures[:5]
            )
            QMessageBox.warning(
                self,
                "작업 취소 (일부 실패/충돌)",
                f"{result.message}\n\n[실패/충돌 내역 일부]\n{sample_failures}",
            )
        else:
            QMessageBox.information(self, "작업 취소 완료", result.message)

        if self.src_input.text().strip():
            self.start_analysis()

    def _update_undo_button_state(self) -> None:
        """복구 가능한 작업 이력 유무에 따라 작업 취소 버튼을 활성화/비활성화한다."""
        has_undo = self.organizer.has_undoable_batch()
        self.btn_undo.setEnabled(has_undo)

    def show_history_dialog(self) -> None:
        """로컬 SQLite DB(sort_history.db) 작업 이력 조회·선택 복구·CSV 내보내기 다이얼로그를 표시한다."""
        dlg = HistoryDialog(self.organizer, parent=self)
        dlg.restore_requested.connect(self.undo_batch_operation)
        dlg.exec()

    def closeEvent(self, event: QCloseEvent) -> None:
        """백그라운드 워커가 실행 중일 때 창을 닫으면 안전하게 중단·대기 후 종료한다."""
        running_workers = [
            w
            for w in (self.analyze_worker, self.organize_worker, self.undo_worker)
            if w is not None and w.isRunning()
        ]
        if running_workers:
            reply = QMessageBox.question(
                self,
                "작업 진행 중",
                "현재 백그라운드 작업이 실행 중입니다.\n작업을 중단하고 프로그램을 종료하시겠습니까?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            for w in running_workers:
                if hasattr(w, "request_cancel"):
                    w.request_cancel()
                w.wait(5000)
        self.thumbnail_manager.wait_for_done(2000)
        self.save_settings()
        super().closeEvent(event)

