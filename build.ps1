# PhotoTidy 검증 및 단일 실행 파일(.exe) 빌드 스크립트
$ErrorActionPreference = "Stop"

Write-Host "[1/3] pytest 전체 테스트 실행..." -ForegroundColor Cyan
.\.venv\Scripts\pytest.exe -v
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "[2/3] 애플리케이션 헬스체크 실행..." -ForegroundColor Cyan
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe main.py --health-check
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "[3/3] PyInstaller 단일 .exe 빌드 실행..." -ForegroundColor Cyan
.\.venv\Scripts\pyinstaller.exe PhotoTidy.spec --clean --noconfirm
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "빌드 완료: dist\PhotoTidy.exe" -ForegroundColor Green
