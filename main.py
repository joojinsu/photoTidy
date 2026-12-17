"""PhotoTidy (윈도우 폴더 날짜별 사진 정리) 메인 진입점 모듈."""

import argparse
import sys
from PySide6.QtWidgets import QApplication

from src.config import AppConfig, setup_logging
from src.ui.main_window import MainWindow


def run_health_check() -> int:
    """마일스톤 1 DoD 검증을 위한 단일 빌드 및 애플리케이션 헬스체크 함수."""
    print(f"[HealthCheck] 앱 이름: {AppConfig.APP_NAME} ({AppConfig.APP_TITLE})")
    print(f"[HealthCheck] 버전: {AppConfig.APP_VERSION}")
    print(f"[HealthCheck] 지원 확장자: {', '.join(AppConfig.SUPPORTED_EXTENSIONS)}")
    print(f"[HealthCheck] 기본 날짜 폴더 포맷: {AppConfig.DEFAULT_DATE_FORMAT}")

    # 헤드리스/오프스크린 환경에서도 안전하게 Qt 위젯 초기화를 검증
    app = QApplication.instance() or QApplication(sys.argv)
    window = MainWindow()
    assert window.windowTitle().startswith(AppConfig.APP_TITLE)
    window.close()
    window.deleteLater()
    app.processEvents()
    print("[HealthCheck] PySide6 MainWindow 초기화 및 의존성 검증 성공 (OK)")
    return 0


def main() -> int:
    """애플리케이션 실행 메인 함수."""
    parser = argparse.ArgumentParser(description=AppConfig.APP_TITLE)
    parser.add_argument(
        "--health-check",
        action="store_true",
        help="애플리케이션 초기화 및 환경 구동 헬스체크를 수행하고 종료합니다.",
    )
    args = parser.parse_args()

    if args.health_check:
        return run_health_check()

    setup_logging()
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
