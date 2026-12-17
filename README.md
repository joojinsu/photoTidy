# PhotoTidy

**PhotoTidy**는 Windows 폴더에 흩어져 있는 사진, RAW 이미지, 동영상을 촬영일 메타데이터 기준으로 연도/월/일 폴더에 안전하게 정리해 주는 **Python + PySide6** 데스크톱 애플리케이션입니다.

---

## 실행 화면

### 1. 폴더 분석 및 파일 목록·미리보기
EXIF·동영상·RAW·파일명 날짜·Unix Timestamp를 통합 분석해 날짜 출처, 예상 경로, 중복 여부, 동반 파일(`.xmp` 등)과 썸네일 미리보기를 한눈에 확인합니다.

![메인 분석 및 미리보기 화면](docs/images/main-analysis.png)

### 2. 예상 폴더 구조 시뮬레이션
정리 실행 전 연도/월/일 폴더별 생성 구조와 예상 파일 수·용량을 트리 뷰로 미리 검토할 수 있습니다.

![폴더 구조 미리보기 화면](docs/images/folder-tree-preview.png)

### 3. SQLite 작업 이력 조회 및 선택 복구(Undo)
로컬 SQLite DB(`sort_history.db`)에 기록된 배치별·개별 파일 처리 내역을 검색/필터링하고, 특정 배치를 선택 복구하거나 CSV로 내보낼 수 있습니다.

![작업 이력 다이얼로그 화면](docs/images/history-dialog.png)

---

## 주요 기능

### 1. 정확한 촬영일 추출 우선순위
메타데이터가 없는 파일(메신저 저장본, 스크린샷 등)도 정확한 날짜로 분류되도록 4단계 우선순위로 촬영일을 추출합니다.
1. **사진/동영상 메타데이터**
   - 사진(JPG, JPEG, PNG, HEIC, HEIF, WEBP, BMP, TIFF): EXIF `DateTimeOriginal` → `DateTimeDigitized` → `DateTime`
   - RAW(`.cr2`, `.cr3`, `.nef`, `.arw`, `.dng`, `.orf`, `.raf`, `.rw2`, `.pef`, `.srw`): Pillow 및 순수 Python TIFF/임베디드 EXIF 파싱
   - 동영상(MP4, MOV, M4V, 3GP 등): Apple QuickTime `com.apple.quicktime.creationdate` 우선 추출 후 `moov → mvhd` 헤더 추출
2. **파일명 날짜 다중 패턴**: `IMG_20240518_143022`, `PXL_20240518_053022123`, `KakaoTalk_20240518_143022123`, `Screenshot_2024-05-18-14-30-22`, `2024-05-18 14.30.22` 등
3. **파일명 Unix Timestamp**: 10자리(초) / 13자리(밀리초) / 16자리(마이크로초) 타임스탬프 인식 및 선택적 `_YYYY-MM-DD` 접미사 부착
4. **파일 수정일(`mtime`) 폴백**

### 2. 동반 파일 & 중복 관리
- **사이드카 & Live Photo 동반 정리**: 동일 폴더의 `.xmp`, `.aae`, `.thm`, `.dop` 사이드카 및 iPhone Live Photo(`.heic`/`.jpg` + 소형 `.mov`)를 주 파일과 함께 정리하고 Undo 시 함께 복원합니다.
- **고속 지연 해시 중복 검사**: 파일 크기가 동일한 경우에만 SHA-256(50MB 초과는 앞/중간/끝 1MB 고속 지문)을 계산하며, **중복 건너뛰기** 또는 **`_duplicates` 폴더 격리** 정책을 선택할 수 있습니다.

### 3. 커스텀 정리 규칙 & 안전장치
- **정리 방식**: 복사(안전 권장) / 이동(원본 이동) 및 이동 후 빈 원본 폴더 정리(Undo 시 폴더 복원)
- **날짜 폴더 구조**: `YYYY/MM/DD`, `YYYY/MM`, `YYYY-MM-DD`, `YYYY/YYYY-MM-DD` + 사진/동영상/RAW 하위 폴더 분리 옵션
- **파일명 규칙**: 원본 유지 / `YYYYMMDD_HHMMSS_` 일시 접두사 / `YYYY-MM-DD_` 날짜 접두사
- **안전장치**: 실행 전 디스크 여유 공간 검사, 개별 파일 실패 내성, `closeEvent` 워커 안전 종료, 분석 후 옵션 변경 시 재분석 안내

### 4. 대량 처리 성능 & UX
- **병렬 분석 & 로컬 캐시**: `ThreadPoolExecutor` 병렬 메타데이터 추출 및 SQLite 캐시(`analysis_cache.db`)
- **`QTableView` + 프록시 모델**: 컬럼 정렬, 실시간 검색, 상태별 필터(전체 / 정리 대상 / 중복 / 메타데이터 없음 / 동영상 / RAW / 이미 정리됨)
- **미리보기 & 편의 기능**: EXIF 회전 보정(`exif_transpose`) + RAW 내장 JPEG 비동기 썸네일(LRU 캐시), 예상 폴더 트리 시뮬레이션 뷰, 드래그 앤 드롭, `QSettings` 자동 저장, 탐색기 연동 컨텍스트 메뉴

### 5. SQLite 작업 이력 & 선택 복구(Undo)
- 모든 복사/이동 내역을 `sort_history.db`(실행 폴더 쓰기 불가 시 `%LOCALAPPDATA%\PhotoTidy` 폴백)에 기록합니다.
- `move` 복구 시 원본 위치의 기존 파일을 덮어쓰지 않고 보호하며 부분 복구 재시도(`PARTIAL_UNDONE`)를 지원합니다.
- **작업 이력 다이얼로그**: 배치 검색·필터, 지연 로딩 조회, 특정 배치 선택 복구, UTF-8 BOM CSV 내보내기, 복구 완료 이력 정리(`VACUUM`)

---

## 프로젝트 구조

```text
photoTidy/
├── main.py                     # 애플리케이션 진입점 (--health-check 지원)
├── PhotoTidy.spec              # PyInstaller 단일 .exe 빌드 설정
├── build.ps1                   # 테스트 -> 헬스체크 -> .exe 빌드 자동화 스크립트
├── requirements.txt            # 런타임 의존성
├── requirements-dev.txt        # 개발/테스트/빌드 전용 의존성
├── .env.example                # 환경 설정 템플릿
├── docs/
│   └── images/                 # README 실행 화면 스크린샷 (PNG)
│       ├── main-analysis.png
│       ├── folder-tree-preview.png
│       └── history-dialog.png
├── src/
│   ├── config.py               # .env 로드, 경로 폴백, RotatingFileHandler 로깅
│   ├── models.py               # PhotoItem, FileOperationRecord, SortBatchRecord, UndoResult
│   ├── metadata.py             # EXIF/RAW/QuickTime/파일명 날짜/타임스탬프 파서
│   ├── cache.py                # SQLite 분석 캐시 (analysis_cache.db)
│   ├── analyzer.py             # 폴더 스캔, 동반 파일 매칭, 지연 해시 중복 검사
│   ├── db.py                   # SQLite 이력 저장소 (HistoryRepository)
│   ├── organizer.py            # 복사/이동 실행, 디스크 검사, 안전 Undo
│   └── ui/
│       ├── main_window.py      # 메인 UI, 드래그 앤 드롭, 폴더 트리, QSettings
│       ├── photo_model.py      # QAbstractTableModel & QSortFilterProxyModel
│       ├── thumbnail_loader.py # LRU 캐시 + QThreadPool 비동기 썸네일 디코더
│       ├── history_dialog.py   # 이력 조회/선택 복구/CSV/VACUUM 다이얼로그
│       └── workers.py          # Analyze / Organize / Undo QThread 워커
└── tests/
    ├── test_core.py
    ├── test_phase1_stability.py
    ├── test_phase2_media.py
    ├── test_phase3_ux.py
    └── test_phase4_advanced.py
```

---

## 설치 및 실행

### 1. 가상환경 생성 및 의존성 설치

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

테스트 및 `.exe` 빌드를 함께 수행하려면 개발 의존성을 추가로 설치합니다.

```powershell
pip install -r requirements-dev.txt
```

### 2. 환경 변수 설정

`.env.example`을 복사해 `.env` 파일을 생성합니다(선택 사항, 미생성 시 기본값 사용).

```powershell
Copy-Item .env.example .env
```

| 환경 변수 | 기본값 | 설명 |
| :--- | :--- | :--- |
| `APP_NAME` | `PhotoTidy` | 애플리케이션 식별명 및 폴백 AppData 폴더명 |
| `APP_TITLE` | `PhotoTidy - 윈도우 폴더 날짜별 사진 정리` | 메인 윈도우 제목 |
| `APP_VERSION` | `1.0.0` | 버전 문자열 |
| `SUPPORTED_EXTENSIONS` | `.jpg,.jpeg,...,.m2ts` | 지원 이미지/동영상 확장자 |
| `SUPPORTED_VIDEO_EXTENSIONS` | `.mp4,.mov,...,.m2ts` | 동영상 판별 확장자 |
| `SUPPORTED_RAW_EXTENSIONS` | `.cr2,.cr3,.nef,.arw,.dng,...` | 지원 RAW 사진 확장자 |
| `SUPPORTED_SIDECAR_EXTENSIONS` | `.xmp,.aae,.thm,.dop` | 동반 정리할 사이드카 확장자 |
| `DEFAULT_DATE_FORMAT` | `%Y/%m/%d` | 기본 날짜 폴더 구조 |
| `TIMESTAMP_SUFFIX_FORMAT` | `%Y-%m-%d` | Unix Timestamp 파일명 접미사 포맷 |
| `APPEND_TIMESTAMP_SUFFIX` | `true` | Unix Timestamp 접미사 기본 활성화 여부 |
| `DEFAULT_SORT_MODE` | `copy` | 기본 정리 방식 (`copy` 또는 `move`) |
| `HISTORY_DB_FILENAME` | `sort_history.db` | 작업 이력 SQLite DB 파일명 |
| `LOG_FILENAME` | `app.log` | 회전 로그 파일명 |

### 3. 애플리케이션 실행

```powershell
.\.venv\Scripts\python.exe main.py
```

헬스체크만 실행하려면:

```powershell
.\.venv\Scripts\python.exe main.py --health-check
```

---

## 테스트 및 단일 실행 파일(`.exe`) 빌드

전체 테스트 실행:

```powershell
.\.venv\Scripts\pytest.exe -v
```

테스트 → 헬스체크 → PyInstaller 단일 실행 파일(`dist\PhotoTidy.exe`) 빌드:

```powershell
.\build.ps1
```
