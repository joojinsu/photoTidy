"""사진(EXIF/RAW), 동영상(QuickTime/mvhd), 파일명 날짜 및 타임스탬프 메타데이터 추출 모듈."""

import re
import struct
from datetime import datetime, timezone
from pathlib import Path

from PIL import ExifTags, Image

from src.config import AppConfig

# HEIC/HEIF 이미지 포맷 지원 등록 (설치되어 있는 경우 자동 활성화)
try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:
    pass

# EXIF 촬영일 관련 태그 ID 매핑
# 36867: DateTimeOriginal (원본 촬영일 - 최우선)
# 36868: DateTimeDigitized (디지털화 일시 - 차선)
# 306: DateTime (파일 변경/메타데이터 일시 - 3순위)
EXIF_DATE_TAG_IDS = (36867, 36868, 306)

# MP4 / QuickTime (mvhd) 기준 시각 (1904-01-01 00:00:00 UTC -> Unix Epoch 1970-01-01 차이 초)
QT_EPOCH_OFFSET = 2082844800

# Unix Timestamp 유효 범위 (2000-01-01 00:00:00 UTC ~ 2038-01-19 03:14:07 UTC)
MIN_UNIX_TS_SEC = 946684800
MAX_UNIX_TS_SEC = 2147483647
_UNIX_TS_PATTERN = re.compile(r"(?<!\d)(\d{10}|\d{13}|\d{16})(?!\d)")
_NON_TS_PREFIX_PATTERN = re.compile(r"(?:tel|phone|order|id|no|num)[-_]?$", re.IGNORECASE)

# 스마트폰/메신저/스크린샷 파일명 날짜 다중 패턴 (우선순위 순)
_FILENAME_DATE_PATTERNS: tuple[tuple[re.Pattern[str], bool], ...] = (
    (
        re.compile(
            r"(?<!\d)((?:19|20)\d{2})[-_.\s](\d{2})[-_.\s](\d{2})"
            r"(?:[\sT_-]+(?:at\s+)?(\d{2})[-_.:](\d{2})[-_.:](\d{2}))(?!\d)",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        re.compile(
            r"(?<!\d)((?:19|20)\d{2})[-_.](\d{2})[-_.](\d{2})[-_T\s](\d{2})(\d{2})(\d{2})(?:\d{1,6})?(?!\d)"
        ),
        True,
    ),
    (
        re.compile(
            r"(?<!\d)((?:19|20)\d{2})(\d{2})(\d{2})[-_T\s](\d{2})(\d{2})(\d{2})(?:\d{1,6})?(?!\d)"
        ),
        True,
    ),
    (
        re.compile(
            r"(?<!\d)((?:19|20)\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?!\d)"
        ),
        True,
    ),
    (
        re.compile(r"(?<!\d)((?:19|20)\d{2})[-_.](\d{2})[-_.](\d{2})(?!\d)"),
        False,
    ),
    (
        re.compile(r"(?<!\d)((?:19|20)\d{2})(\d{2})(\d{2})(?!\d)"),
        False,
    ),
)

_ALREADY_DATETIME_PREFIX_RE = re.compile(r"^\d{8}[_-]\d{6}(?:$|[_-])")
_ALREADY_DATE_PREFIX_RE = re.compile(r"^\d{4}[-_]\d{2}[-_]\d{2}(?:$|[_-])")


def extract_date_from_filename(stem: str) -> datetime | None:
    """파일명(확장자 제외)에서 스마트폰·메신저·스크린샷 날짜 패턴을 우선순위에 따라 추출한다."""
    if not stem:
        return None

    for pattern, has_time in _FILENAME_DATE_PATTERNS:
        for match in pattern.finditer(stem):
            groups = match.groups()
            try:
                year, month, day = int(groups[0]), int(groups[1]), int(groups[2])
                if not (1990 <= year <= 2100):
                    continue
                if has_time:
                    hour, minute, second = int(groups[3]), int(groups[4]), int(groups[5])
                    return datetime(year, month, day, hour, minute, second)
                return datetime(year, month, day)
            except ValueError:
                continue
    return None


def extract_unix_timestamp_from_stem(stem: str) -> datetime | None:
    """파일 이름(확장자 제외)에서 Unix Timestamp(10자리 초, 13자리 밀리초, 16자리 마이크로초)를 추출한다."""
    if not stem:
        return None

    for match in _UNIX_TS_PATTERN.finditer(stem):
        token = match.group(1)
        length = len(token)

        prefix_slice = stem[max(0, match.start() - 12) : match.start()]
        if length == 10 and _NON_TS_PREFIX_PATTERN.search(prefix_slice):
            continue

        if length == 10 and token.startswith(("19", "20")):
            try:
                datetime.strptime(token[:8], "%Y%m%d")
                continue
            except ValueError:
                pass

        raw_val = int(token)
        if length == 10:
            sec = float(raw_val)
        elif length == 13:
            sec = raw_val / 1000.0
        else:
            sec = raw_val / 1_000_000.0

        if MIN_UNIX_TS_SEC <= sec <= MAX_UNIX_TS_SEC:
            try:
                return datetime.fromtimestamp(sec)
            except (OSError, OverflowError, ValueError):
                continue

    return None


def build_target_filename(
    file_path: Path,
    append_timestamp_date: bool = True,
    suffix_format: str = AppConfig.TIMESTAMP_SUFFIX_FORMAT,
    taken_date: datetime | None = None,
    filename_template: str = "original",
) -> tuple[str, datetime | None]:
    """Unix Timestamp 접미사 및 커스텀 파일명 접두사 규칙을 적용해 대상 파일명을 생성한다."""
    ts_dt = extract_unix_timestamp_from_stem(file_path.stem)
    stem = file_path.stem

    if ts_dt is not None and append_timestamp_date:
        date_suffix = f"_{ts_dt.strftime(suffix_format)}"
        if not stem.endswith(date_suffix):
            stem = f"{stem}{date_suffix}"

    if taken_date is not None:
        if filename_template == "datetime_prefix" and not _ALREADY_DATETIME_PREFIX_RE.match(stem):
            stem = f"{taken_date.strftime('%Y%m%d_%H%M%S')}_{stem}"
        elif filename_template == "date_prefix" and not _ALREADY_DATE_PREFIX_RE.match(stem):
            stem = f"{taken_date.strftime('%Y-%m-%d')}_{stem}"

    return f"{stem}{file_path.suffix}", ts_dt


def _parse_exif_date_string(raw_str: str) -> datetime | None:
    """EXIF 날짜 문자열(예: '2026:11:09 14:30:00')을 datetime 객체로 변환한다."""
    if not raw_str or not isinstance(raw_str, str):
        return None

    cleaned = raw_str.strip().rstrip("\x00").strip()
    if not cleaned or cleaned.startswith("0000:00:00"):
        return None

    date_formats = (
        "%Y:%m:%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
        "%Y:%m:%d %H:%M",
        "%Y:%m:%d",
        "%Y-%m-%d",
    )
    candidates = [cleaned]
    if len(cleaned) >= 19:
        candidates.append(cleaned[:19])

    for candidate in candidates:
        for fmt in date_formats:
            try:
                return datetime.strptime(candidate, fmt)
            except ValueError:
                continue
    return None


def _parse_quicktime_iso_date(raw_str: str) -> datetime | None:
    """QuickTime creationdate ISO-8601 문자열(예: '2024-08-15T18:30:00+0900')을 파싱한다."""
    if not raw_str:
        return None
    cleaned = raw_str.strip().rstrip("\x00").strip()
    if not cleaned:
        return None

    tz_match = re.search(r"([+-]\d{2})(\d{2})$", cleaned)
    if tz_match:
        cleaned = f"{cleaned[:tz_match.start()]}{tz_match.group(1)}:{tz_match.group(2)}"

    try:
        if cleaned.endswith("Z"):
            dt_utc = datetime.fromisoformat(cleaned[:-1] + "+00:00")
            dt = dt_utc.astimezone().replace(tzinfo=None)
        else:
            dt = datetime.fromisoformat(cleaned)
            if dt.tzinfo is not None:
                dt = dt.replace(tzinfo=None)
        if 1990 <= dt.year <= 2100:
            return dt
    except ValueError:
        return None
    return None


def _extract_quicktime_creation_date(meta_bytes: bytes) -> datetime | None:
    """moov -> meta 박스 내부의 keys/ilst에서 com.apple.quicktime.creationdate를 추출한다."""
    n = len(meta_bytes)
    if n < 8:
        return None

    offset = 0
    if n >= 12 and meta_bytes[:4] == b"\x00\x00\x00\x00":
        probe_type = meta_bytes[8:12]
        if probe_type in (b"hdlr", b"keys", b"ilst"):
            offset = 4

    keys_list: list[bytes] = []
    ilst_slice: bytes | None = None

    pos = offset
    while pos + 8 <= n:
        box_size, box_type = struct.unpack(">I4s", meta_bytes[pos : pos + 8])
        hdr_size = 8
        if box_size == 1 and pos + 16 <= n:
            box_size = struct.unpack(">Q", meta_bytes[pos + 8 : pos + 16])[0]
            hdr_size = 16
        elif box_size == 0:
            box_size = n - pos

        if box_size < hdr_size or pos + box_size > n:
            break

        payload = meta_bytes[pos + hdr_size : pos + box_size]
        if box_type == b"keys" and len(payload) >= 8:
            entry_count = struct.unpack(">I", payload[4:8])[0]
            k_pos = 8
            for _ in range(min(entry_count, 512)):
                if k_pos + 8 > len(payload):
                    break
                key_size = struct.unpack(">I", payload[k_pos : k_pos + 4])[0]
                if key_size < 8 or k_pos + key_size > len(payload):
                    break
                keys_list.append(payload[k_pos + 8 : k_pos + key_size])
                k_pos += key_size
        elif box_type == b"ilst":
            ilst_slice = payload

        pos += box_size

    if not keys_list or ilst_slice is None:
        return None

    target_idx: int | None = None
    for idx, key_name in enumerate(keys_list, start=1):
        if key_name == b"com.apple.quicktime.creationdate":
            target_idx = idx
            break

    if target_idx is None:
        return None

    i_pos = 0
    ilst_len = len(ilst_slice)
    while i_pos + 8 <= ilst_len:
        item_size, item_idx = struct.unpack(">II", ilst_slice[i_pos : i_pos + 8])
        if item_size < 8 or i_pos + item_size > ilst_len:
            break
        if item_idx == target_idx:
            d_pos = i_pos + 8
            item_end = i_pos + item_size
            while d_pos + 16 <= item_end:
                d_size, d_type = struct.unpack(">I4s", ilst_slice[d_pos : d_pos + 8])
                if d_size < 16 or d_pos + d_size > item_end:
                    break
                if d_type == b"data":
                    val_bytes = ilst_slice[d_pos + 16 : d_pos + d_size]
                    val_str = val_bytes.decode("utf-8", errors="ignore")
                    parsed = _parse_quicktime_iso_date(val_str)
                    if parsed:
                        return parsed
                d_pos += d_size
        i_pos += item_size

    return None


def extract_video_date(file_path: Path, mtime: float | None = None) -> tuple[datetime, str]:
    """MP4/MOV/M4V/3GP 동영상 컨테이너에서 촬영 일시를 고속 추출한다."""
    ext = file_path.suffix.lower()
    if ext in (".mp4", ".mov", ".m4v", ".3gp"):
        mvhd_dt: datetime | None = None
        quicktime_dt: datetime | None = None
        try:
            file_size = file_path.stat().st_size
            with open(file_path, "rb") as f:
                pos = 0
                while pos + 8 <= file_size:
                    f.seek(pos)
                    header = f.read(8)
                    if len(header) < 8:
                        break
                    box_size, box_type = struct.unpack(">I4s", header)
                    header_size = 8
                    if box_size == 1:
                        ext_size_bytes = f.read(8)
                        if len(ext_size_bytes) < 8:
                            break
                        box_size = struct.unpack(">Q", ext_size_bytes)[0]
                        header_size = 16
                    elif box_size == 0:
                        box_size = file_size - pos

                    if box_size < header_size:
                        break

                    if box_type == b"moov":
                        moov_end = min(pos + box_size, file_size)
                        sub_pos = pos + header_size
                        while sub_pos + 8 <= moov_end:
                            f.seek(sub_pos)
                            sub_hdr = f.read(8)
                            if len(sub_hdr) < 8:
                                break
                            sub_size, sub_type = struct.unpack(">I4s", sub_hdr)
                            sub_hdr_size = 8
                            if sub_size == 1:
                                ext_b = f.read(8)
                                if len(ext_b) < 8:
                                    break
                                sub_size = struct.unpack(">Q", ext_b)[0]
                                sub_hdr_size = 16
                            elif sub_size == 0:
                                sub_size = moov_end - sub_pos

                            if sub_size < sub_hdr_size:
                                break

                            if sub_type == b"meta" and sub_size <= 10 * 1024 * 1024:
                                meta_payload = f.read(sub_size - sub_hdr_size)
                                qt_candidate = _extract_quicktime_creation_date(meta_payload)
                                if qt_candidate is not None:
                                    quicktime_dt = qt_candidate
                                    break
                            elif sub_type == b"mvhd" and mvhd_dt is None:
                                mvhd_data = f.read(20)
                                if len(mvhd_data) >= 8:
                                    version = mvhd_data[0]
                                    if version == 0 and len(mvhd_data) >= 8:
                                        creation_time = struct.unpack(">I", mvhd_data[4:8])[0]
                                    elif version == 1 and len(mvhd_data) >= 12:
                                        creation_time = struct.unpack(">Q", mvhd_data[4:12])[0]
                                    else:
                                        creation_time = 0

                                    if creation_time > QT_EPOCH_OFFSET:
                                        unix_ts = creation_time - QT_EPOCH_OFFSET
                                        dt = datetime.fromtimestamp(unix_ts, tz=timezone.utc).astimezone().replace(tzinfo=None)
                                        if 1990 <= dt.year <= 2100:
                                            mvhd_dt = dt
                            sub_pos += sub_size
                        break
                    pos += box_size
        except Exception:
            pass

        if quicktime_dt is not None:
            return quicktime_dt, "동영상 메타데이터"
        if mvhd_dt is not None:
            return mvhd_dt, "동영상 메타데이터"

    ts = mtime if mtime is not None else file_path.stat().st_mtime
    return datetime.fromtimestamp(ts), "파일 수정일"


def _parse_tiff_exif_date(data: bytes, tiff_offset: int = 0) -> datetime | None:
    """TIFF/EXIF 헤더 바이트에서 DateTimeOriginal / DateTimeDigitized / DateTime 태그를 추출한다."""
    data_len = len(data)
    if tiff_offset < 0 or tiff_offset + 8 > data_len:
        return None

    magic = data[tiff_offset : tiff_offset + 4]
    if magic in (b"II\x2a\x00", b"IIRO", b"IIRS", b"II\x55\x00"):
        endian = "<"
    elif magic == b"MM\x00\x2a":
        endian = ">"
    else:
        return None

    ifd0_rel = struct.unpack(f"{endian}I", data[tiff_offset + 4 : tiff_offset + 8])[0]

    def _read_ifd(rel_offset: int) -> dict[int, tuple[int, int, int, bytes]]:
        abs_pos = tiff_offset + rel_offset
        if abs_pos < tiff_offset or abs_pos + 2 > data_len:
            return {}
        count = struct.unpack(f"{endian}H", data[abs_pos : abs_pos + 2])[0]
        entries: dict[int, tuple[int, int, int, bytes]] = {}
        entry_pos = abs_pos + 2
        for _ in range(min(count, 256)):
            if entry_pos + 12 > data_len:
                break
            tag, field_type, val_count, val_offset = struct.unpack(
                f"{endian}HHII", data[entry_pos : entry_pos + 12]
            )
            inline_bytes = data[entry_pos + 8 : entry_pos + 12]
            entries[tag] = (field_type, val_count, val_offset, inline_bytes)
            entry_pos += 12
        return entries

    def _read_ascii(entry: tuple[int, int, int, bytes]) -> str | None:
        field_type, val_count, val_offset, inline_bytes = entry
        if field_type != 2 or val_count <= 0 or val_count > 128:
            return None
        if val_count <= 4:
            raw = inline_bytes[:val_count]
        else:
            start = tiff_offset + val_offset
            end = start + val_count
            if start < tiff_offset or end > data_len:
                return None
            raw = data[start:end]
        return raw.decode("ascii", errors="ignore")

    ifd0 = _read_ifd(ifd0_rel)
    if not ifd0:
        return None

    exif_ifd: dict[int, tuple[int, int, int, bytes]] = {}
    if 0x8769 in ifd0:
        exif_ifd = _read_ifd(ifd0[0x8769][2])

    for tag_id, source_ifd in (
        (0x9003, exif_ifd),
        (0x9004, exif_ifd),
        (0x0132, ifd0),
    ):
        if tag_id in source_ifd:
            raw_str = _read_ascii(source_ifd[tag_id])
            if raw_str:
                parsed = _parse_exif_date_string(raw_str)
                if parsed:
                    return parsed
    return None


def extract_raw_exif_date(file_path: Path) -> datetime | None:
    """RAW 파일(CR2/CR3/NEF/ARW/DNG/ORF/RAF/RW2 등)에서 EXIF 촬영일을 추출한다."""
    try:
        with Image.open(file_path) as img:
            exif_data = img.getexif()
            if exif_data:
                exif_ifd = {}
                try:
                    exif_ifd = exif_data.get_ifd(ExifTags.IFD.Exif) or {}
                except Exception:
                    exif_ifd = {}
                for tag_id in EXIF_DATE_TAG_IDS:
                    raw_val = exif_ifd.get(tag_id) or exif_data.get(tag_id)
                    if isinstance(raw_val, bytes):
                        raw_val = raw_val.decode("utf-8", errors="ignore")
                    if raw_val:
                        parsed = _parse_exif_date_string(str(raw_val))
                        if parsed:
                            return parsed
    except Exception:
        pass

    try:
        with open(file_path, "rb") as f:
            header = f.read(524288)
    except OSError:
        return None

    direct = _parse_tiff_exif_date(header, 0)
    if direct is not None:
        return direct

    for marker in (b"II\x2a\x00", b"MM\x00\x2a"):
        search_from = 1
        attempts = 0
        while attempts < 16:
            pos = header.find(marker, search_from)
            if pos == -1:
                break
            parsed = _parse_tiff_exif_date(header, pos)
            if parsed is not None:
                return parsed
            search_from = pos + 4
            attempts += 1

    return None


def extract_raw_preview_bytes(file_path: Path) -> bytes | None:
    """RAW 파일 내부에 임베딩된 JPEG 미리보기 이미지를 추출한다 (앞 4MB 스캔)."""
    try:
        with open(file_path, "rb") as f:
            buf = f.read(4 * 1024 * 1024)
    except OSError:
        return None

    search_from = 0
    while True:
        soi = buf.find(b"\xff\xd8\xff", search_from)
        if soi == -1:
            return None
        eoi = buf.find(b"\xff\xd9", soi + 3)
        if eoi == -1:
            return None
        jpeg_len = (eoi + 2) - soi
        if jpeg_len >= 4096:
            return buf[soi : eoi + 2]
        search_from = soi + 3


def _fallback_filename_or_mtime(
    file_path: Path, mtime: float | None = None
) -> tuple[datetime, str]:
    """메타데이터가 없는 파일에 대해 파일명 날짜 -> Unix Timestamp -> 파일 수정일 순으로 추출한다."""
    fn_dt = extract_date_from_filename(file_path.stem)
    if fn_dt is not None:
        return fn_dt, "파일명 날짜"

    ts_dt = extract_unix_timestamp_from_stem(file_path.stem)
    if ts_dt is not None:
        return ts_dt, "파일명 타임스탬프"

    ts = mtime if mtime is not None else file_path.stat().st_mtime
    return datetime.fromtimestamp(ts), "파일 수정일"


def extract_photo_date(file_path: Path, mtime: float | None = None) -> tuple[datetime, str]:
    """사진(EXIF/RAW) 또는 동영상(QuickTime/mvhd)에서 촬영일을 우선 추출하고,
    없을 경우 파일명 날짜 패턴 -> 파일명 Unix Timestamp -> 파일 수정일(mtime) 순으로 반환한다.
    """
    ext = file_path.suffix.lower()
    if ext in AppConfig.SUPPORTED_VIDEO_EXTENSIONS:
        dt, source = extract_video_date(file_path, mtime=mtime)
        if source == "동영상 메타데이터":
            return dt, source
        return _fallback_filename_or_mtime(file_path, mtime=mtime)

    if ext in AppConfig.SUPPORTED_RAW_EXTENSIONS:
        raw_dt = extract_raw_exif_date(file_path)
        if raw_dt is not None:
            return raw_dt, "EXIF"
        return _fallback_filename_or_mtime(file_path, mtime=mtime)

    try:
        with Image.open(file_path) as img:
            exif_data = img.getexif()
            if exif_data:
                exif_ifd = {}
                try:
                    exif_ifd = exif_data.get_ifd(ExifTags.IFD.Exif) or {}
                except Exception:
                    exif_ifd = {}

                for tag_id in EXIF_DATE_TAG_IDS:
                    raw_val = exif_ifd.get(tag_id) or exif_data.get(tag_id)
                    if isinstance(raw_val, bytes):
                        raw_val = raw_val.decode("utf-8", errors="ignore")
                    if raw_val:
                        parsed = _parse_exif_date_string(str(raw_val))
                        if parsed:
                            return parsed, "EXIF"
    except Exception:
        pass

    return _fallback_filename_or_mtime(file_path, mtime=mtime)
