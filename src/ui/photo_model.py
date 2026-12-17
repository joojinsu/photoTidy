"""대량 사진·동영상 목록의 가상화 렌더링, 실시간 검색·필터 및 네이티브 정렬을 담당하는 모델/뷰 모듈."""

from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QSortFilterProxyModel,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableView

from src.models import PhotoItem

METADATA_DATE_SOURCES = frozenset(
    {"EXIF", "동영상 메타데이터", "파일명 날짜", "파일명 타임스탬프"}
)


class PhotoTableModel(QAbstractTableModel):
    """PhotoItem 리스트를 QTableView에 가상화 바인딩하는 테이블 모델."""

    SORT_ROLE = Qt.ItemDataRole.UserRole + 1
    ITEM_ROLE = Qt.ItemDataRole.UserRole + 2

    HEADERS: tuple[str, ...] = (
        "선택",
        "파일명",
        "촬영일 (추출 날짜)",
        "날짜 출처",
        "예상 날짜 폴더 (연/월/일)",
        "크기",
        "중복 / 진행 상태",
    )

    selection_changed_by_user = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._items: list[PhotoItem] = []

    def set_items(self, items: list[PhotoItem]) -> None:
        """분석 결과 목록을 모델에 일괄 반영한다."""
        self.beginResetModel()
        self._items = list(items)
        self.endResetModel()

    def refresh_all(self) -> None:
        """현재 모델 행들의 표시 데이터(상태/체크박스 등)를 일괄 갱신한다."""
        if not self._items:
            return
        top_left = self.index(0, 0)
        bottom_right = self.index(len(self._items) - 1, len(self.HEADERS) - 1)
        self.dataChanged.emit(top_left, bottom_right)

    def item_at(self, row: int) -> PhotoItem | None:
        """지정된 소스 행 인덱스의 PhotoItem을 반환한다."""
        if 0 <= row < len(self._items):
            return self._items[row]
        return None

    def items(self) -> list[PhotoItem]:
        """모델에 보관된 전체 PhotoItem 목록을 반환한다."""
        return self._items

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._items)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self.HEADERS)

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
            and 0 <= section < len(self.HEADERS)
        ):
            return self.HEADERS[section]
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == 0:
            return base | Qt.ItemFlag.ItemIsUserCheckable
        return base

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = index.row()
        col = index.column()
        if not (0 <= row < len(self._items)):
            return None
        item = self._items[row]

        if role == self.ITEM_ROLE:
            return item

        if role == Qt.ItemDataRole.CheckStateRole and col == 0:
            return Qt.CheckState.Checked if item.selected else Qt.CheckState.Unchecked

        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return ""
            if col == 1:
                return (
                    f"{item.file_name} (+{len(item.companion_files)})"
                    if item.has_companions
                    else item.file_name
                )
            if col == 2:
                return item.formatted_date
            if col == 3:
                return item.date_source
            if col == 4:
                return f"{item.target_rel_dir}/{item.target_path.name}"
            if col == 5:
                if item.file_size >= 1024 * 1024:
                    return f"{item.file_size / (1024 * 1024):,.1f} MB"
                return f"{item.file_size / 1024:,.1f} KB"
            if col == 6:
                return item.status_text

        if role == Qt.ItemDataRole.ForegroundRole:
            if col == 3 and item.date_source in METADATA_DATE_SOURCES:
                return QColor("#1d4ed8")
            if col == 6:
                if item.is_duplicate:
                    return QColor("#dc2626")
                if item.is_already_sorted:
                    return QColor("#2563eb")
                if item.status_text.startswith("실패"):
                    return QColor("#b91c1c")
                return QColor("#15803d")

        if role == self.SORT_ROLE:
            if col == 0:
                return 1 if item.selected else 0
            if col == 1:
                return item.file_name.lower()
            if col == 2:
                return item.taken_date.timestamp()
            if col == 3:
                return item.date_source
            if col == 4:
                return f"{item.target_rel_dir}/{item.target_path.name}".lower()
            if col == 5:
                return item.file_size
            if col == 6:
                return item.status_text

        return None

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if (
            index.isValid()
            and index.column() == 0
            and role == Qt.ItemDataRole.CheckStateRole
            and 0 <= index.row() < len(self._items)
        ):
            checked = Qt.CheckState(value) == Qt.CheckState.Checked
            self._items[index.row()].selected = checked
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
            self.selection_changed_by_user.emit()
            return True
        return False


class PhotoFilterProxyModel(QSortFilterProxyModel):
    """파일명/경로 검색과 상태별 필터링 및 타입 기반 정렬을 수행하는 프록시 모델."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._search_text: str = ""
        self._filter_mode: str = "all"
        self.setSortRole(PhotoTableModel.SORT_ROLE)
        self.setDynamicSortFilter(True)

    def _trigger_filter_refresh(self) -> None:
        """Qt 버전에 맞춰 deprecated 경고 없이 필터 상태를 갱신한다."""
        if hasattr(self, "beginFilterChange") and hasattr(self, "endFilterChange"):
            self.beginFilterChange()
            self.endFilterChange()
        else:
            self.invalidateFilter()

    def set_search_text(self, text: str) -> None:
        """실시간 검색어를 반영하여 표시 행을 필터링한다."""
        self._search_text = text.strip().lower()
        self._trigger_filter_refresh()

    def set_filter_mode(self, mode: str) -> None:
        """상태 필터 모드(all, target, duplicate, no_meta, video, raw, already_sorted)를 반영한다."""
        self._filter_mode = mode or "all"
        self._trigger_filter_refresh()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        src_model = self.sourceModel()
        if not isinstance(src_model, PhotoTableModel):
            return True
        item = src_model.item_at(source_row)
        if item is None:
            return False

        mode = self._filter_mode
        if mode == "target":
            if item.is_duplicate or item.is_already_sorted:
                return False
        elif mode == "duplicate":
            if not item.is_duplicate:
                return False
        elif mode == "no_meta":
            if item.date_source in METADATA_DATE_SOURCES:
                return False
        elif mode == "video":
            if not item.is_video:
                return False
        elif mode == "raw":
            if not item.is_raw:
                return False
        elif mode == "already_sorted":
            if not item.is_already_sorted:
                return False

        if self._search_text:
            haystack = " ".join(
                [
                    item.file_name,
                    item.target_rel_dir,
                    item.target_path.name,
                    item.date_source,
                    *(c.name for c in item.companion_files),
                ]
            ).lower()
            if self._search_text not in haystack:
                return False

        return True

    def item_at_proxy_row(self, proxy_row: int) -> PhotoItem | None:
        """정렬/필터된 프록시 행 인덱스에 해당하는 PhotoItem을 반환한다."""
        src_model = self.sourceModel()
        if not isinstance(src_model, PhotoTableModel):
            return None
        proxy_idx = self.index(proxy_row, 0)
        if not proxy_idx.isValid():
            return None
        src_idx = self.mapToSource(proxy_idx)
        return src_model.item_at(src_idx.row())

    def visible_items(self) -> list[PhotoItem]:
        """현재 필터 조건을 통과하여 화면에 보이는 PhotoItem 목록을 반환한다."""
        result: list[PhotoItem] = []
        for row in range(self.rowCount()):
            item = self.item_at_proxy_row(row)
            if item is not None:
                result.append(item)
        return result


class PhotoTableView(QTableView):
    """QTableView 기반 사진 목록 테이블 (기존 rowCount() 호출 호환 헬퍼 포함)."""

    def rowCount(self) -> int:
        """현재 프록시 모델에 표시 중인 행 개수를 반환한다."""
        model = self.model()
        return model.rowCount() if model is not None else 0
