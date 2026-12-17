# `PhotoTidy` (`folder_sort`) 고도화 구현 계획 및 로드맵

## 1. 프로젝트 현황 파악 (As-Is)

`PhotoTidy`는 **Python 3.14 + PySide6** 기반의 Windows 데스크톱 사진·동영상 날짜별 자동 정리 애플리케이션입니다. 현재 MVP 마일스톤 1~3이 완료되어 기본 기능과 통합 테스트, PyInstaller 단일 `.exe` 패키징 구성을 갖추고 있습니다.

### 현재 아키텍처

```mermaid
flowchart TD
    Main["main.py (CLI / QApplication)"] --> UI["src/ui/main_window.py (MainWindow)"]
    UI --> Workers["src/ui/workers.py (Analyze / Organize / Undo QThread)"]
    Workers --> Analyzer["src/analyzer.py (EXIF / MP4 mvhd / Unix TS / Lazy SHA-256)"]
    Workers --> Organizer["src/organizer.py (Copy / Move / SQLite Undo)"]
    Analyzer --> Models["src/models.py (PhotoItem / SortBatchRecord)"]
    Organizer --> Models
    Analyzer --> Config["src/config.py (.env / Frozen Path)"]
    Organizer --> Config
    Organizer --> DB[("sort_history.db (SQLite)")]
```

---

## 2. 단계별 고도화 로드맵

### Phase 1: 안정성·데이터 무결성 및 핵심 결함 수정 (최우선) ✅ 완료
- [x] **정리 작업 중 단일 파일 실패 내성 및 디스크 여유 공간 사전 검사**: `try/except OSError`로 개별 파일 실패 시 전체 중단 방지, `finally`에서 성공분 SQLite 커밋 보장, `shutil.disk_usage()` 기반 여유 공간 사전 확인
- [x] **SQLite N+1 쿼리 제거 및 지연 조회(Lazy Load) 최적화**: `has_undoable_batch()` 경량 쿼리(`SELECT 1 ... LIMIT 1`), `batch_id`/`status` 인덱스 추가, 이력 다이얼로그 배치 요약/개별 작업 지연 로딩
- [x] **안전한 Undo(복구) 및 부분 복구 재시도 지원**: `move` 복구 시 원본 위치 동명 파일 덮어쓰기 방지, `file_operations.restored` 추적 및 `PARTIAL_UNDONE` 상태 도입, `UndoWorker` 중단(`request_cancel`) 지원
- [x] **재귀 스캔(`recursive=True`) 및 동일/하위 대상 폴더 중복 판정 수정**: `target_dir`가 `source_dir` 하위일 때 스캔 트리에서 자동 제외, `YYYY`/`YYYY-MM`/`YYYY-MM-DD` 폴더 패턴 인덱싱 지원, 이미 최종 위치에 있는 파일 `이미 정리됨` 상태 분류
- [x] **UI 스레드 안전 종료 및 옵션 불일치 방지**: `closeEvent`로 실행 중 워커 안전 중단/대기, 작업 중 UI 잠금(`_set_busy_state`), 분석 후 경로/옵션 변경 시 실행 버튼 잠금 및 재분석 안내
- [x] **쓰기 권한 폴백 DB 경로 및 회전 파일 로깅 도입**: 실행 폴더 쓰기 불가 시 `%LOCALAPPDATA%\PhotoTidy` 자동 폴백, `RotatingFileHandler` 기반 로그 기록

**Phase 1 완료 조건 (Verification)**:
- `pytest` 전체 통과 (기존 `tests/test_core.py` 3건 + 신규 `tests/test_phase1_stability.py` 통과)
- `main.py --health-check` 정상 종료(Exit Code 0)

---

### Phase 2: 날짜 추출 정확도 & 미디어 포맷 고도화 ✅ 완료
- [x] **스마트폰·메신저 파일명 날짜 다중 패턴 파서**: `IMG_20240518_143022`, `PXL_`, `VID_`, `KakaoTalk_`, `Screenshot_` 등 파일명 날짜 추출 및 추출 우선순위 체계화(`메타데이터 → 파일명 날짜 패턴 → Unix Timestamp → 파일 수정일`)
- [x] **Unix Timestamp 접미사 옵션화 및 오탐 방지 강화**: `_YYYY-MM-DD` 부착 여부 UI 체크박스 제어 및 일반 숫자 오탐 방지
- [x] **Apple QuickTime / iPhone 동영상 메타데이터 & EXIF 회전 보정**: `com.apple.quicktime.creationdate` 우선 파싱 후 `mvhd` 폴백, 썸네일 미리보기에 `ImageOps.exif_transpose()` 적용
- [x] **RAW 포맷 및 Live Photo/사이드카(`.xmp`, `.aae`) 동반 정리 옵션 지원**

**Phase 2 완료 조건 (Verification)**:
- 다양한 파일명·QuickTime 메타데이터·EXIF 회전 이미지 단위 테스트 통과 및 `pytest` 전체 회귀 테스트 통과

---

### Phase 3: 대량 처리 성능 & UX/UI 고도화 ✅ 완료
- [x] **`QTableView` + `QAbstractTableModel` + `QSortFilterProxyModel` 전환**: 대량 파일 렌더링 성능 개선, 컬럼 정렬, 실시간 검색, 상태별 필터(전체/정리 대상/중복/메타데이터 없음/동영상)
- [x] **멀티스레드 분석 병렬화 및 비동기 썸네일 로더**: `ThreadPoolExecutor` 기반 메타데이터 추출 병렬화, `(path, size, mtime_ns)` 캐시, LRU 썸네일 캐시
- [x] **실사용 UX 편의 기능 강화**: 폴더 드래그 앤 드롭, `QSettings` 사용자 설정 유지, 폴더 트리 시뮬레이션 뷰, 컨텍스트 메뉴(원본 열기/탐색기에서 열기) 및 완료 후 대상 폴더 열기 버튼

**Phase 3 완료 조건 (Verification)**:
- 대량 파일 UI 모델/프록시 필터링 및 설정 저장 테스트 통과, 수동 UI 플로우 검증

---

### Phase 4: 고급 정리 기능, 아키텍처 리팩토링 & 배포 품질 ✅ 완료
- [x] **고급 정리 규칙**: 중복 파일 `_duplicates` 격리 옵션, 커스텀 폴더·파일명 템플릿, 이동 후 빈 원본 폴더 정리(Undo 복원 포함)
- [x] **이력 관리 고도화**: 특정 활성 배치 선택 복구, CSV 리포트 내보내기, 오래된 이력 정리(`VACUUM`)
- [x] **모듈 리팩토링 및 테스트·패키징 완성**: `src/db.py`, `src/metadata.py`, `src/ui/` 컴포넌트 분리, 테스트 모듈 세분화, PyInstaller 빌드 스펙 및 아이콘/버전 정보 정비

**Phase 4 완료 조건 (Verification)**:
- 전체 단위/통합/UI 테스트 통과 및 PyInstaller 단일 `.exe` 빌드/실행 검증
