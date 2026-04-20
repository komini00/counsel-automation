"""
회의녹음 폴더 감시 → 새 음성파일 감지 시 자동 회의록 생성
watchdog 기반 폴더 모니터링

환경변수:
    WATCH_DIR  # 감시 대상 폴더 (예: "G:/내 드라이브/회의녹음")
"""

import os
import time
import subprocess
import sys
from pathlib import Path
from dotenv import load_dotenv
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

load_dotenv(Path(__file__).parent.parent / ".env")
load_dotenv(Path(__file__).parent / ".env")

WATCH_DIR = Path(os.getenv("WATCH_DIR", str(Path(__file__).parent / "input")))
TRANSCRIBE_SCRIPT = Path(__file__).parent / "transcribe.py"
SUPPORTED_EXTENSIONS = {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".webm", ".mp4", ".aac"}
SETTLE_SECONDS = 5  # 파일 복사 완료 대기 시간


class AudioHandler(FileSystemEventHandler):
    def __init__(self):
        self.pending = {}

    def on_created(self, event):
        if event.is_directory:
            return
        path = Path(event.src_path)
        if path.suffix.lower() in SUPPORTED_EXTENSIONS:
            print(f"\n[감지] 새 음성파일: {path.name}")
            self.pending[str(path)] = time.time()

    def on_modified(self, event):
        if event.is_directory:
            return
        path = Path(event.src_path)
        if str(path) in self.pending:
            self.pending[str(path)] = time.time()

    def process_ready_files(self):
        now = time.time()
        ready = [p for p, t in self.pending.items() if now - t >= SETTLE_SECONDS]
        for path_str in ready:
            del self.pending[path_str]
            path = Path(path_str)
            if not path.exists():
                continue
            print(f"\n{'='*50}\n[처리 시작] {path.name}\n{'='*50}")
            try:
                env = os.environ.copy()
                env["PYTHONIOENCODING"] = "utf-8"
                subprocess.run(
                    [sys.executable, str(TRANSCRIBE_SCRIPT), str(path)],
                    check=True, env=env,
                )
                print(f"[완료] {path.name} 회의록 생성 완료!")
            except subprocess.CalledProcessError as e:
                print(f"[오류] {path.name} 처리 실패: {e}")
            print(f"\n[대기중] 새 음성파일을 기다리는 중... (Ctrl+C로 종료)")


def main():
    WATCH_DIR.mkdir(parents=True, exist_ok=True)
    handler = AudioHandler()
    observer = Observer()
    observer.schedule(handler, str(WATCH_DIR), recursive=True)
    observer.start()

    print(f"[회의록 자동화] 폴더 감시 시작")
    print(f"  감시 폴더: {WATCH_DIR}")
    print(f"  지원 형식: {', '.join(sorted(SUPPORTED_EXTENSIONS))}")
    print(f"  대기 시간: {SETTLE_SECONDS}초 (파일 복사 완료 대기)")
    print(f"\n[대기중] 새 음성파일을 기다리는 중... (Ctrl+C로 종료)")

    try:
        while True:
            handler.process_ready_files()
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[종료] 감시 중단")
        observer.stop()
    observer.join()


if __name__ == "__main__":
    main()
