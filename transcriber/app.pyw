"""
회의록 자동화 데스크톱 앱
- 시스템 트레이 상주
- 지정 폴더 자동 감시
- 파일 처리 전 카테고리 선택 (전화/회의/수업 → Notion 폴더 연동)
- Windows 알림

환경변수:
    WATCH_DIR              # 감시 폴더 (예: Google Drive 동기화 경로)
    NOTION_API_KEY         # Notion 업로드용
    (선택) OBSIDIAN_VAULT  # 옵시디언 볼트 경로
"""

import os
import sys
import json
import time
import threading
import tkinter as tk
from tkinter import ttk, filedialog
from pathlib import Path
from datetime import datetime

APP_DIR = Path(__file__).parent.resolve()
sys.path.insert(0, str(APP_DIR))
os.chdir(APP_DIR)

from dotenv import load_dotenv
load_dotenv(APP_DIR.parent / ".env")
load_dotenv(APP_DIR / ".env")

from transcribe import process_audio, SUPPORTED_EXTENSIONS, MATERIAL_EXTENSIONS
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

# === 설정 ===
WATCH_DIR = Path(os.getenv("WATCH_DIR", str(APP_DIR / "input")))
SETTLE_SECONDS = 5
ICON_SIZE = 64
NOTION_FOLDERS_FILE = APP_DIR / "notion_folders.json"


def _create_notion_page(title: str, parent_page_id: str) -> str:
    """Notion API로 하위 페이지 생성, page_id 반환"""
    api_key = os.getenv("NOTION_API_KEY", "")
    if not api_key:
        raise RuntimeError("NOTION_API_KEY가 .env에 설정되지 않았습니다")

    import requests
    resp = requests.post(
        "https://api.notion.com/v1/pages",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Notion-Version": "2022-06-28",
            "Content-Type": "application/json",
        },
        json={
            "parent": {"page_id": parent_page_id},
            "properties": {"title": {"title": [{"text": {"content": title}}]}},
        },
        timeout=15,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Notion API 오류 ({resp.status_code})")
    return resp.json()["id"].replace("-", "")


CATEGORY_COLORS = {"전화": "#E67E22", "회의": "#3498DB", "수업": "#2ECC71"}


def load_config() -> dict:
    """notion_folders.json: 카테고리 → Notion 페이지 ID 매핑.
    처음 실행 시 사용자가 GUI에서 카테고리를 추가하고, 그 하위 폴더를 연동한다."""
    if NOTION_FOLDERS_FILE.exists():
        with open(NOTION_FOLDERS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    # 기본 템플릿: 카테고리 3개 + page_id는 사용자가 채움
    return {
        "categories": {
            "전화": {"page_id": "", "children": {}},
            "회의": {"page_id": "", "children": {}},
            "수업": {"page_id": "", "children": {}},
        },
        "last_category": "",
        "last_sub": {},
    }


def save_config(data: dict):
    with open(NOTION_FOLDERS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def create_icon_image(color="#4A90D9"):
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (ICON_SIZE, ICON_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 4, 60, 60], radius=12, fill=color)
    draw.rectangle([18, 14, 46, 50], fill="white")
    draw.rectangle([18, 14, 36, 24], fill="#E8E8E8")
    draw.rectangle([22, 28, 42, 30], fill="#4A90D9")
    draw.rectangle([22, 34, 38, 36], fill="#4A90D9")
    draw.rectangle([22, 40, 40, 42], fill="#4A90D9")
    return img


# === 카테고리 선택 팝업 ===

class CategoryDialog:
    def __init__(self, parent, config, filename=""):
        self.result = None
        self.config = config
        self.material_paths = []
        self.dialog = tk.Toplevel(parent)
        self.dialog.title("분류 선택")
        self.dialog.geometry("420x340")
        self.dialog.transient(parent)
        self.dialog.grab_set()
        self.dialog.update_idletasks()
        x = (self.dialog.winfo_screenwidth() - 420) // 2
        y = (self.dialog.winfo_screenheight() - 340) // 2
        self.dialog.geometry(f"+{x}+{y}")
        self.dialog.configure(bg="#F5F5F5")
        self._build(filename)
        self.dialog.protocol("WM_DELETE_WINDOW", self._cancel)

    def _build(self, filename):
        main = ttk.Frame(self.dialog, padding=20)
        main.pack(fill=tk.BOTH, expand=True)

        if filename:
            ttk.Label(main, text=filename, font=("Consolas", 9),
                      foreground="#888").pack(anchor=tk.W, pady=(0, 12))

        ttk.Label(main, text="분류를 선택하세요",
                  font=("맑은 고딕", 12, "bold")).pack(anchor=tk.W, pady=(0, 8))

        cat_frame = ttk.Frame(main)
        cat_frame.pack(fill=tk.X, pady=(0, 12))

        self.cat_var = tk.StringVar(value=self.config.get("last_category", ""))
        categories = list(self.config.get("categories", {}).keys())

        for i, cat in enumerate(categories):
            color = CATEGORY_COLORS.get(cat, "#888")
            btn = tk.Button(
                cat_frame, text=cat, font=("맑은 고딕", 12, "bold"),
                bg=color, fg="white", activebackground=color,
                relief=tk.FLAT, padx=20, pady=10, cursor="hand2",
                command=lambda c=cat: self._select_category(c),
            )
            btn.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0 if i == 0 else 6, 0))

        self.sub_frame = ttk.LabelFrame(main, text="하위 폴더", padding=8)
        self.sub_var = tk.StringVar()
        self.sub_combo = ttk.Combobox(
            self.sub_frame, textvariable=self.sub_var,
            state="readonly", font=("맑은 고딕", 10),
        )
        self.sub_combo.pack(fill=tk.X)
        self.add_sub_btn = ttk.Button(
            self.sub_frame, text="+ 새 하위폴더", command=self._add_sub_folder,
        )
        self.add_sub_btn.pack(anchor=tk.E, pady=(6, 0))

        self.mat_frame = ttk.LabelFrame(main, text="강의자료 추가 (선택사항)", padding=8)

        mat_list_frame = ttk.Frame(self.mat_frame)
        mat_list_frame.pack(fill=tk.X)
        self.mat_listbox = tk.Listbox(
            mat_list_frame, height=3, font=("Consolas", 8),
            selectmode=tk.SINGLE, bg="#F0F0F0",
        )
        self.mat_listbox.pack(side=tk.LEFT, fill=tk.X, expand=True)

        mat_btn_col = ttk.Frame(mat_list_frame)
        mat_btn_col.pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(mat_btn_col, text="파일 추가", width=9,
                   command=self._add_material).pack()
        ttk.Button(mat_btn_col, text="제거", width=9,
                   command=self._remove_material).pack(pady=(4, 0))

        ttk.Label(self.mat_frame,
                  text="PPT·PDF·DOCX 등 강의자료를 추가하면 전사 정확도가 높아집니다.",
                  font=("맑은 고딕", 8), foreground="#888").pack(anchor=tk.W, pady=(4, 0))

        btn_frame = ttk.Frame(main)
        btn_frame.pack(fill=tk.X, side=tk.BOTTOM, pady=(12, 0))
        ttk.Button(btn_frame, text="취소", command=self._cancel).pack(side=tk.RIGHT)
        self.ok_btn = ttk.Button(btn_frame, text="처리 시작", command=self._ok)
        self.ok_btn.pack(side=tk.RIGHT, padx=(0, 8))
        self.ok_btn.state(["disabled"])

        last = self.config.get("last_category", "")
        if last and last in categories:
            self._select_category(last)

    def _select_category(self, cat):
        self.cat_var.set(cat)
        cat_data = self.config.get("categories", {}).get(cat, {})
        children = cat_data.get("children", {})

        if children:
            self.sub_frame.pack(fill=tk.X, pady=(0, 4))
            subs = list(children.keys())
            self.sub_combo["values"] = subs
            last_sub = self.config.get("last_sub", {}).get(cat, "")
            if last_sub in subs:
                self.sub_var.set(last_sub)
            elif subs:
                self.sub_var.set(subs[0])
            self.ok_btn.state(["!disabled"])
        else:
            self.sub_frame.pack_forget()
            self.sub_var.set("")
            self.ok_btn.state(["!disabled"])

        if cat == "수업":
            self.mat_frame.pack(fill=tk.X, pady=(0, 4))
            self.dialog.geometry("420x480")
        else:
            self.mat_frame.pack_forget()
            self.dialog.geometry("420x340")

    def _add_sub_folder(self):
        add_win = tk.Toplevel(self.dialog)
        add_win.title("하위 폴더 추가")
        add_win.geometry("350x100")
        add_win.transient(self.dialog)
        add_win.grab_set()

        f = ttk.Frame(add_win, padding=16)
        f.pack(fill=tk.BOTH, expand=True)

        ttk.Label(f, text="이름 (예: 관광학개론)").pack(anchor=tk.W)
        name_e = ttk.Entry(f, font=("맑은 고딕", 10))
        name_e.pack(fill=tk.X, pady=(0, 8))
        name_e.focus_set()

        status_var = tk.StringVar()
        status_label = ttk.Label(f, textvariable=status_var, foreground="#888")
        status_label.pack(anchor=tk.W)

        def do_add():
            name = name_e.get().strip()
            if not name:
                return
            cat = self.cat_var.get()
            parent_id = self.config["categories"][cat].get("page_id", "")
            if not parent_id:
                status_var.set("오류: 상위 카테고리에 Notion page_id가 없습니다. notion_folders.json을 먼저 설정하세요.")
                status_label.configure(foreground="#E74C3C")
                return
            status_var.set("Notion 페이지 생성 중...")
            add_win.update()
            try:
                pid = _create_notion_page(name, parent_id)
            except Exception as e:
                status_var.set(f"오류: {e}")
                status_label.configure(foreground="#E74C3C")
                return
            self.config["categories"][cat]["children"][name] = pid
            save_config(self.config)
            subs = list(self.config["categories"][cat]["children"].keys())
            self.sub_combo["values"] = subs
            self.sub_var.set(name)
            add_win.destroy()

        btn_frame = ttk.Frame(f)
        btn_frame.pack(fill=tk.X)
        ttk.Button(btn_frame, text="추가", command=do_add).pack(side=tk.RIGHT)
        name_e.bind("<Return>", lambda e: do_add())

    def _add_material(self):
        exts = "*.pptx *.pdf *.docx *.txt *.md"
        paths = filedialog.askopenfilenames(
            title="강의자료 선택",
            filetypes=[("강의자료", exts), ("모든 파일", "*.*")],
        )
        for p in paths:
            if p not in self.material_paths:
                self.material_paths.append(p)
                self.mat_listbox.insert(tk.END, Path(p).name)

    def _remove_material(self):
        sel = self.mat_listbox.curselection()
        if sel:
            idx = sel[0]
            self.mat_listbox.delete(idx)
            self.material_paths.pop(idx)

    def _ok(self):
        cat = self.cat_var.get()
        sub = self.sub_var.get()
        if not cat:
            return
        self.config["last_category"] = cat
        if "last_sub" not in self.config:
            self.config["last_sub"] = {}
        if sub:
            self.config["last_sub"][cat] = sub
        save_config(self.config)

        cat_data = self.config["categories"][cat]
        if sub and sub in cat_data.get("children", {}):
            page_id = cat_data["children"][sub]
        else:
            page_id = cat_data.get("page_id", "")

        self.result = (cat, sub, page_id, [Path(p) for p in self.material_paths])
        self.dialog.destroy()

    def _cancel(self):
        self.result = None
        self.dialog.destroy()

    def show(self):
        self.dialog.wait_window()
        return self.result


# === 폴더 감시 ===

class AudioWatcher(FileSystemEventHandler):
    def __init__(self, app):
        self.app = app
        self.pending = {}

    def on_created(self, event):
        if event.is_directory:
            return
        path = Path(event.src_path)
        if path.suffix.lower() in SUPPORTED_EXTENSIONS:
            self.app.log(f"[감지] 새 파일: {path.name}")
            self.pending[str(path)] = time.time()

    def on_modified(self, event):
        if event.is_directory:
            return
        path = Path(event.src_path)
        if str(path) in self.pending:
            self.pending[str(path)] = time.time()

    def check_ready(self):
        now = time.time()
        ready = [p for p, t in self.pending.items() if now - t >= SETTLE_SECONDS]
        for path_str in ready:
            del self.pending[path_str]
            path = Path(path_str)
            if path.exists():
                self.app.process_file(path)


# === 메인 앱 ===

class MeetingApp:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("회의록 자동화")
        self.root.geometry("600x480")
        self.root.minsize(500, 380)
        self.root.configure(bg="#F5F5F5")

        self.watching = False
        self.processing = False
        self.observer = None
        self.handler = None
        self.tray_icon = None
        self.check_timer = None
        self.config = load_config()

        self._build_ui()
        self._setup_tray()
        self._setup_protocol()

        if WATCH_DIR.exists():
            self.root.after(500, self.toggle_watch)

    def _build_ui(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Title.TLabel", font=("맑은 고딕", 14, "bold"), background="#F5F5F5")
        style.configure("Status.TLabel", font=("맑은 고딕", 10), background="#F5F5F5")
        style.configure("Action.TButton", font=("맑은 고딕", 10), padding=8)

        main = ttk.Frame(self.root, padding=16)
        main.pack(fill=tk.BOTH, expand=True)

        header = ttk.Frame(main)
        header.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(header, text="회의록 자동화", style="Title.TLabel").pack(side=tk.LEFT)
        self.status_var = tk.StringVar(value="대기 중")
        self.status_label = ttk.Label(header, textvariable=self.status_var,
                                       style="Status.TLabel", foreground="#888")
        self.status_label.pack(side=tk.RIGHT)

        watch_frame = ttk.LabelFrame(main, text="폴더 감시", padding=8)
        watch_frame.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(watch_frame, text=str(WATCH_DIR),
                  font=("Consolas", 9), foreground="#555").pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.watch_btn_var = tk.StringVar(value="감시 시작")
        ttk.Button(watch_frame, textvariable=self.watch_btn_var,
                   command=self.toggle_watch, width=10).pack(side=tk.RIGHT, padx=(8, 0))

        btn_frame = ttk.Frame(main)
        btn_frame.pack(fill=tk.X, pady=(0, 8))
        ttk.Button(btn_frame, text="파일 선택하여 처리",
                   command=self.select_file, style="Action.TButton").pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(btn_frame, text="출력 폴더",
                   command=self.open_output, style="Action.TButton").pack(side=tk.RIGHT, padx=(8, 0))

        log_frame = ttk.LabelFrame(main, text="처리 로그", padding=4)
        log_frame.pack(fill=tk.BOTH, expand=True)

        self.log_text = tk.Text(log_frame, font=("Consolas", 9), bg="#1E1E1E", fg="#D4D4D4",
                                insertbackground="#D4D4D4", wrap=tk.WORD, state=tk.DISABLED,
                                relief=tk.FLAT, padx=8, pady=8)
        scrollbar = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.pack(fill=tk.BOTH, expand=True)

        self.log_text.tag_configure("time", foreground="#6A9955")
        self.log_text.tag_configure("info", foreground="#D4D4D4")
        self.log_text.tag_configure("success", foreground="#4EC9B0")
        self.log_text.tag_configure("error", foreground="#F44747")
        self.log_text.tag_configure("highlight", foreground="#DCDCAA")

        ttk.Label(main, text="창을 닫으면 시스템 트레이로 최소화됩니다",
                  font=("맑은 고딕", 8), foreground="#AAA").pack(anchor=tk.W, pady=(6, 0))

        self.log("회의록 자동화 앱이 시작되었습니다.", tag="highlight")

    def _setup_tray(self):
        try:
            import pystray
            icon_image = create_icon_image()
            menu = pystray.Menu(
                pystray.MenuItem("열기", self._tray_show, default=True),
                pystray.MenuItem("파일 선택", self._tray_select_file),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("종료", self._tray_quit),
            )
            self.tray_icon = pystray.Icon("회의록", icon_image, "회의록 자동화", menu)
            threading.Thread(target=self.tray_icon.run, daemon=True).start()
        except ImportError:
            self.tray_icon = None

    def _setup_protocol(self):
        self.root.protocol("WM_DELETE_WINDOW", self._minimize_to_tray)

    def _minimize_to_tray(self):
        if self.tray_icon:
            self.root.withdraw()
            self._notify("회의록 자동화", "시스템 트레이에서 계속 실행 중입니다.")
        else:
            self._quit()

    def _tray_show(self, icon=None, item=None):
        self.root.after(0, self._show_window)

    def _show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _tray_select_file(self, icon=None, item=None):
        self.root.after(0, self.select_file)
        self.root.after(0, self._show_window)

    def _tray_quit(self, icon=None, item=None):
        self.root.after(0, self._quit)

    def _quit(self):
        self.stop_watch()
        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.root.destroy()

    def _notify(self, title, message):
        try:
            from winotify import Notification
            toast = Notification(app_id="회의록 자동화", title=title, msg=message, duration="short")
            toast.show()
        except Exception:
            pass

    def log(self, message, tag="info"):
        def _append():
            self.log_text.configure(state=tk.NORMAL)
            timestamp = datetime.now().strftime("%H:%M:%S")
            self.log_text.insert(tk.END, f"[{timestamp}] ", "time")
            self.log_text.insert(tk.END, f"{message}\n", tag)
            self.log_text.see(tk.END)
            self.log_text.configure(state=tk.DISABLED)
        self.root.after(0, _append)

    def set_status(self, text, color="#888"):
        def _update():
            self.status_var.set(text)
            self.status_label.configure(foreground=color)
            if self.tray_icon:
                self.tray_icon.title = f"회의록 — {text}"
        self.root.after(0, _update)

    def toggle_watch(self):
        if self.watching:
            self.stop_watch()
        else:
            self.start_watch()

    def start_watch(self):
        if not WATCH_DIR.exists():
            self.log(f"감시 폴더 없음: {WATCH_DIR}", tag="error")
            return
        self.handler = AudioWatcher(self)
        self.observer = Observer()
        self.observer.schedule(self.handler, str(WATCH_DIR), recursive=True)
        self.observer.start()
        self.watching = True
        self.watch_btn_var.set("감시 중지")
        self.set_status("감시 중", "#4EC9B0")
        self.log(f"폴더 감시 시작: {WATCH_DIR}", tag="success")
        self._check_loop()

    def stop_watch(self):
        if self.observer:
            self.observer.stop()
            self.observer.join(timeout=3)
            self.observer = None
        self.watching = False
        self.handler = None
        self.watch_btn_var.set("감시 시작")
        self.set_status("대기 중", "#888")
        if self.check_timer:
            self.root.after_cancel(self.check_timer)
            self.check_timer = None
        self.log("폴더 감시 중지")

    def _check_loop(self):
        if self.handler and self.watching:
            self.handler.check_ready()
            self.check_timer = self.root.after(1000, self._check_loop)

    def select_file(self):
        if self.processing:
            self.log("이미 처리 중입니다.", tag="error")
            return
        exts = " ".join(f"*{e}" for e in sorted(SUPPORTED_EXTENSIONS))
        file_path = filedialog.askopenfilename(
            title="회의 녹음 파일 선택",
            filetypes=[("음성 파일", exts), ("모든 파일", "*.*")],
            initialdir=str(WATCH_DIR) if WATCH_DIR.exists() else str(Path.home()),
        )
        if file_path:
            self.process_file(Path(file_path))

    def process_file(self, audio_path: Path):
        if self.processing:
            self.log(f"[대기] 처리 중 — {audio_path.name} 건너뜀", tag="error")
            return

        self._show_window()
        self.config = load_config()
        dlg = CategoryDialog(self.root, self.config, audio_path.name)
        result = dlg.show()

        if result is None:
            self.log(f"취소됨: {audio_path.name}", tag="info")
            return

        category, sub, page_id, extra_materials = result
        label = f"{category} > {sub}" if sub else category
        self.log(f"분류: {label}", tag="highlight")
        if extra_materials:
            self.log(f"강의자료 {len(extra_materials)}개: {', '.join(p.name for p in extra_materials)}", tag="info")

        self.processing = True
        threading.Thread(
            target=self._process_worker,
            args=(audio_path, page_id, label, category, extra_materials, sub),
            daemon=True,
        ).start()

    def _process_worker(self, audio_path: Path, notion_page_id: str, label: str,
                        category: str = "", extra_materials: list = None, sub_name: str = ""):
        self.set_status("처리 중...", "#DCDCAA")
        self.log(f"처리 시작: {audio_path.name}", tag="highlight")
        self._notify("회의록 처리 시작", f"[{label}] {audio_path.name}")

        original_parent_id = os.environ.get("NOTION_PARENT_PAGE_ID", "")
        if notion_page_id:
            os.environ["NOTION_PARENT_PAGE_ID"] = notion_page_id
            import transcribe
            transcribe.NOTION_PARENT_PAGE_ID = notion_page_id

        materials = [f for f in audio_path.parent.iterdir()
                     if f.is_file() and f.suffix.lower() in MATERIAL_EXTENSIONS]
        if extra_materials:
            existing_names = {m.name for m in materials}
            for p in extra_materials:
                if p.name not in existing_names:
                    materials.append(p)
        if materials:
            self.log(f"자료 {len(materials)}개 포함: {', '.join(m.name for m in materials)}", tag="info")

        original_print = __builtins__["print"] if isinstance(__builtins__, dict) else __builtins__.print

        def log_print(*args, **kwargs):
            msg = " ".join(str(a) for a in args)
            if msg.strip():
                tag = "success" if "완료" in msg else "info"
                if "오류" in msg or "실패" in msg:
                    tag = "error"
                self.log(msg.strip(), tag=tag)

        if isinstance(__builtins__, dict):
            __builtins__["print"] = log_print
        else:
            import builtins
            builtins.print = log_print

        try:
            output_file = process_audio(str(audio_path), materials, category=category, sub_name=sub_name)
            self.log(f"완료! [{label}] → {Path(output_file).name}", tag="success")
            self._notify("회의록 완료!", f"[{label}] {Path(output_file).name}")
        except Exception as e:
            self.log(f"오류: {e}", tag="error")
            self._notify("회의록 오류", str(e)[:100])
        finally:
            if isinstance(__builtins__, dict):
                __builtins__["print"] = original_print
            else:
                import builtins
                builtins.print = original_print
            if original_parent_id:
                os.environ["NOTION_PARENT_PAGE_ID"] = original_parent_id
            self.processing = False
            status = "감시 중" if self.watching else "대기 중"
            color = "#4EC9B0" if self.watching else "#888"
            self.set_status(status, color)

    def open_output(self):
        output_dir = APP_DIR / "output"
        output_dir.mkdir(exist_ok=True)
        os.startfile(str(output_dir))

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    app = MeetingApp()
    app.run()
