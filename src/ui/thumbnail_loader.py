"""비동기 백그라운드 썸네일 디코딩 및 LRU 캐시를 제공하는 미리보기 로더 모듈."""

import io
from collections import OrderedDict
from pathlib import Path
from typing import Callable

from PIL import Image, ImageOps
from PIL.ImageQt import ImageQt
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtGui import QImage, QPixmap

from src.analyzer import extract_raw_preview_bytes
from src.models import PhotoItem


class ThumbnailCache:
    """(경로, 수정시각 ns) 키 기반 고정 용량 LRU QPixmap 캐시."""

    def __init__(self, max_items: int = 256) -> None:
        self.max_items = max(1, max_items)
        self._store: OrderedDict[tuple[str, int], QPixmap] = OrderedDict()

    def get(self, key: tuple[str, int]) -> QPixmap | None:
        pixmap = self._store.get(key)
        if pixmap is not None:
            self._store.move_to_end(key)
        return pixmap

    def put(self, key: tuple[str, int], pixmap: QPixmap) -> None:
        self._store[key] = pixmap
        self._store.move_to_end(key)
        while len(self._store) > self.max_items:
            self._store.popitem(last=False)

    def clear(self) -> None:
        self._store.clear()

    def __len__(self) -> int:
        return len(self._store)


def decode_thumbnail_qimage(
    path: Path,
    is_raw: bool,
    max_size: tuple[int, int] = (260, 240),
) -> QImage | None:
    """워커 스레드 안전하게 이미지/RAW 파일에서 EXIF 회전이 보정된 QImage 썸네일을 디코딩한다."""

    def _convert(img: Image.Image) -> QImage:
        try:
            img.draft("RGB", max_size)
        except Exception:
            pass
        transposed = ImageOps.exif_transpose(img)
        img_copy = transposed.convert("RGBA")
        img_copy.thumbnail(max_size)
        return ImageQt(img_copy).copy()

    try:
        with Image.open(path) as img:
            return _convert(img)
    except Exception:
        if is_raw:
            preview_bytes = extract_raw_preview_bytes(path)
            if preview_bytes:
                try:
                    with Image.open(io.BytesIO(preview_bytes)) as embedded:
                        return _convert(embedded)
                except Exception:
                    return None
        return None


class ThumbnailSignals(QObject):
    """썸네일 디코딩 완료 시그널 브리지."""

    # mtime_ns는 64비트 정수이므로 C++ int(32비트) 오버플로 방지를 위해 object로 전달
    loaded = Signal(int, str, object, object)  # request_id, path_str, mtime_ns, QImage | None


class ThumbnailTask(QRunnable):
    """QThreadPool에서 실행되는 단일 썸네일 디코딩 태스크."""

    def __init__(
        self,
        request_id: int,
        path: Path,
        mtime_ns: int,
        is_raw: bool,
        signals: ThumbnailSignals,
    ) -> None:
        super().__init__()
        self.request_id = request_id
        self.path = path
        self.mtime_ns = mtime_ns
        self.is_raw = is_raw
        self.signals = signals

    def run(self) -> None:
        qimage = decode_thumbnail_qimage(self.path, is_raw=self.is_raw)
        self.signals.loaded.emit(
            self.request_id, str(self.path), self.mtime_ns, qimage
        )


class ThumbnailManager(QObject):
    """LRU 캐시와 QThreadPool을 결합하여 썸네일을 비동기 로드하고 최신 선택만 반영하는 매니저."""

    def __init__(self, parent: QObject | None = None, max_cache: int = 256) -> None:
        super().__init__(parent)
        self.cache = ThumbnailCache(max_items=max_cache)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self._request_id = 0
        self._pending_callbacks: dict[int, Callable[[QPixmap | None], None]] = {}

        self._signals = ThumbnailSignals(self)
        self._signals.loaded.connect(self._on_task_loaded)

    def clear_cache(self) -> None:
        self.cache.clear()

    def request_thumbnail(
        self,
        item: PhotoItem,
        on_ready: Callable[[QPixmap | None], None],
        force_async: bool = False,
    ) -> bool:
        """썸네일을 요청한다. 캐시 히트 등으로 즉시 완료되면 True, 비동기 로딩 중이면 False를 반환한다."""
        self._request_id += 1
        current_id = self._request_id

        try:
            st = item.source_path.stat()
            mtime_ns = st.st_mtime_ns
            file_size = st.st_size
        except OSError:
            on_ready(None)
            return True

        cache_key = (str(item.source_path), mtime_ns)
        cached = self.cache.get(cache_key)
        if cached is not None:
            on_ready(cached)
            return True

        # 테스트 및 소형 파일(<= 64KB) 즉시 응답 경로 (force_async=True이면 항상 스레드풀 사용)
        if not force_async and file_size <= 64 * 1024:
            qimage = decode_thumbnail_qimage(item.source_path, is_raw=item.is_raw)
            if qimage is not None and not qimage.isNull():
                pixmap = QPixmap.fromImage(qimage)
                self.cache.put(cache_key, pixmap)
                on_ready(pixmap)
            else:
                on_ready(None)
            return True

        self._pending_callbacks = {current_id: on_ready}
        task = ThumbnailTask(
            request_id=current_id,
            path=item.source_path,
            mtime_ns=mtime_ns,
            is_raw=item.is_raw,
            signals=self._signals,
        )
        self.pool.start(task)
        return False

    def _on_task_loaded(
        self, request_id: int, path_str: str, mtime_ns: int, qimage: QImage | None
    ) -> None:
        pixmap: QPixmap | None = None
        if qimage is not None and not qimage.isNull():
            pixmap = QPixmap.fromImage(qimage)
            self.cache.put((path_str, mtime_ns), pixmap)

        callback = self._pending_callbacks.pop(request_id, None)
        if callback is not None and request_id == self._request_id:
            callback(pixmap)

    def wait_for_done(self, msecs: int = 3000) -> bool:
        """진행 중인 썸네일 디코딩 태스크가 종료될 때까지 대기한다."""
        return self.pool.waitForDone(msecs)
