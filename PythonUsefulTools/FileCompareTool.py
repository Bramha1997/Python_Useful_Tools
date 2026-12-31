import ctypes
import ctypes.wintypes
import difflib
import filecmp
import fnmatch
import hashlib
import json
import os
import shutil
import socket
import sys
import threading
import tkinter as tk
import zipfile
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import pandas as pd
from PIL import Image, ImageChops, ImageOps, ImageTk
from pypdf import PdfReader

from PIL import Image, ImageChops, ImageOps, ImageStat, ImageTk

try:
    import docx
    HAS_DOCX = True
except ImportError:
    HAS_DOCX = False

try:
    from pygments import lex
    from pygments.lexers import guess_lexer_for_filename
    from pygments.token import Token
    HAS_PYGMENTS = True
except ImportError:
    HAS_PYGMENTS = False

IPC_PORT = 58432
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif", ".tiff"}
CONFIG_PATH = Path.home() / ".diffpro_history.json"

THEMES = {
    "dark": {
        "bg": "#1e1e1e",
        "panel": "#252526",
        "tab_bg": "#2d2d2d",
        "tab_fg": "#cccccc",
        "tab_sel": "#007acc",
        "btn_bg": "#0e639c",
        "btn_active": "#1177bb",
        "fg": "#d4d4d4",
        "muted": "#858585",
        "status": "#9cdcfe",
        "heading": "#333333",
        "entry_bg": "#2d2d2d",
        "entry_fg": "#ffffff",
        "del_line": ("#3c1a1a", "#e6a199"),
        "del_inline": ("#8c2626", "#ffffff"),
        "add_line": ("#183320", "#a3d9a5"),
        "add_inline": ("#286e3c", "#ffffff"),
        "empty": "#2a2d2e",
        "active_diff": "#264f78",
        "search_hit": ("#b58900", "#000000"),
        "tree_mod": "#dcdcaa",
        "tree_left": "#f48771",
        "tree_right": "#89d185",
        "tree_same": "#808080",
        "syn_kw": "#569cd6",
        "syn_str": "#ce9178",
        "syn_com": "#6a9955",
        "syn_num": "#b5cea8",
        "syn_fn": "#dcdcaa",
    },
    "light": {
        "bg": "#f3f3f3",
        "panel": "#ffffff",
        "tab_bg": "#e1e1e1",
        "tab_fg": "#333333",
        "tab_sel": "#007acc",
        "btn_bg": "#007acc",
        "btn_active": "#005a9e",
        "fg": "#1e1e1e",
        "muted": "#6e6e6e",
        "status": "#005a9e",
        "heading": "#e4e4e4",
        "entry_bg": "#ffffff",
        "entry_fg": "#1e1e1e",
        "del_line": ("#ffebe9", "#82071e"),
        "del_inline": ("#ff8182", "#000000"),
        "add_line": ("#e6ffec", "#116329"),
        "add_inline": ("#7ee787", "#000000"),
        "empty": "#eaeef2",
        "active_diff": "#cce5ff",
        "search_hit": ("#ffdf5d", "#000000"),
        "tree_mod": "#9a6700",
        "tree_left": "#cf222e",
        "tree_right": "#1a7f37",
        "tree_same": "#6e7781",
        "syn_kw": "#0000ff",
        "syn_str": "#a31515",
        "syn_com": "#008000",
        "syn_num": "#098658",
        "syn_fn": "#795e26",
    },
}


# =============================================================================
# NATIVE WINDOWS DRAG-AND-DROP HOOK
# =============================================================================
class WindowsDropHandler:
    """Hooks Windows WM_DROPFILES via ctypes safely on 32-bit and 64-bit Windows."""

    WM_DROPFILES = 0x0233
    GWL_WNDPROC = -4

    def __init__(self, root: tk.Tk, callback):
        self.root = root
        self.callback = callback
        self._old_wndproc = None
        self._new_wndproc = None

        if sys.platform != "win32":
            return

        self.root.update_idletasks()
        hwnd = self.root.winfo_id()

        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32

        is_64bit = ctypes.sizeof(ctypes.c_void_p) == 8
        LONG_PTR = ctypes.c_longlong if is_64bit else ctypes.c_long
        UINT_PTR = ctypes.c_ulonglong if is_64bit else ctypes.c_uint

        WNDPROC = ctypes.WINFUNCTYPE(
            LONG_PTR, ctypes.wintypes.HWND, ctypes.wintypes.UINT, UINT_PTR, LONG_PTR
        )

        set_window_long = user32.SetWindowLongPtrW if is_64bit else user32.SetWindowLongW
        set_window_long.argtypes = [ctypes.wintypes.HWND, ctypes.c_int, WNDPROC]
        set_window_long.restype = LONG_PTR

        call_window_proc = user32.CallWindowProcW
        call_window_proc.argtypes = [
            LONG_PTR, ctypes.wintypes.HWND, ctypes.wintypes.UINT, UINT_PTR, LONG_PTR
        ]
        call_window_proc.restype = LONG_PTR

        shell32.DragAcceptFiles.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.BOOL]
        shell32.DragQueryFileW.argtypes = [
            UINT_PTR, ctypes.wintypes.UINT, ctypes.wintypes.LPWSTR, ctypes.wintypes.UINT
        ]
        shell32.DragQueryFileW.restype = ctypes.wintypes.UINT
        shell32.DragFinish.argtypes = [UINT_PTR]

        shell32.DragAcceptFiles(hwnd, True)

        def py_wndproc(h, msg, wparam, lparam):
            if msg == self.WM_DROPFILES:
                count = shell32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)
                dropped = []
                for i in range(count):
                    length = shell32.DragQueryFileW(wparam, i, None, 0) + 1
                    buf = ctypes.create_unicode_buffer(length)
                    shell32.DragQueryFileW(wparam, i, buf, length)
                    dropped.append(buf.value)
                shell32.DragFinish(wparam)
                if dropped:
                    x, y = self.root.winfo_pointerxy()
                    self.root.after(0, lambda p=dropped, px=x, py=y: self.callback(p, px, py))
                return 0
            return call_window_proc(self._old_wndproc, h, msg, wparam, lparam)

        self._new_wndproc = WNDPROC(py_wndproc)
        self._old_wndproc = set_window_long(hwnd, self.GWL_WNDPROC, self._new_wndproc)


def try_forward_to_existing_instance(paths: list[str]) -> bool:
    if not paths:
        return False
    try:
        with socket.create_connection(("127.0.0.1", IPC_PORT), timeout=0.35) as sock:
            payload = "\n".join(str(Path(p).resolve()) for p in paths)
            sock.sendall(payload.encode("utf-8"))
        return True
    except OSError:
        return False


class DiffProApp(tk.Tk):
    def __init__(self, initial_paths: list[str] | None = None):
        super().__init__()
        self.title("DiffPro - Desktop File, Folder & Image Compare")
        self.geometry("1480x900")
        
        # Open maximized (Windows / macOS) with a fallback for Linux
        try:
            self.state("zoomed")
        except tk.TclError:
            self.attributes("-zoomed", True)

        self.current_theme = "dark"
        self.diff_block_lines: list[tuple[int, int]] = []
        self.diff_chunks: list[dict] = []
        self.current_diff_idx = -1
        self.folder_records: list[tuple[tuple[str, str, str, str, str, str], str]] = []
        self.last_lines1: list[str] = []
        self.last_lines2: list[str] = []

        # Image state
        self.raw_im1: Image.Image | None = None
        self.raw_im2: Image.Image | None = None
        self.img_zoom = 1.0

        # History & internal state
        self.recent_history: list[dict] = self._load_history()
        self._pending_cli_paths: list[str] = []
        self._cli_batch_timer = None
        self._syncing_scroll = False
        self._folder_scan_running = False

        self._build_menu_bar()
        self._build_ui()
        self._apply_theme(self.current_theme)
        self._bind_shortcuts()
        self._bind_drag_and_drop()
        self._start_ipc_listener()

        if initial_paths:
            self.after(100, lambda: self.handle_incoming_paths(initial_paths))

    # =========================================================================
    # RECENT HISTORY PERSISTENCE
    # =========================================================================
    def _load_history(self) -> list[dict]:
        try:
            if CONFIG_PATH.exists():
                data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data[:10]
        except Exception:
            pass
        return []

    def _save_history_entry(self, kind: str, left: str, right: str):
        if not left or not right:
            return
        entry = {"kind": kind, "left": left, "right": right}
        self.recent_history = [
            h for h in self.recent_history if not (h["kind"] == kind and h["left"] == left and h["right"] == right)
        ]
        self.recent_history.insert(0, entry)
        self.recent_history = self.recent_history[:10]
        try:
            CONFIG_PATH.write_text(json.dumps(self.recent_history, indent=2), encoding="utf-8")
        except Exception:
            pass
        self._refresh_recent_menu()

    def _refresh_recent_menu(self):
        if not hasattr(self, "recent_menu"):
            return
        self.recent_menu.delete(0, tk.END)
        if not self.recent_history:
            self.recent_menu.add_command(label="(No recent comparisons)", state=tk.DISABLED)
            return
        for item in self.recent_history:
            l_name = Path(item["left"]).name
            r_name = Path(item["right"]).name
            label = f"[{item['kind'].upper()}] {l_name}  <->  {r_name}"
            self.recent_menu.add_command(
                label=label,
                command=lambda it=item: self._open_history_item(it)
            )
        self.recent_menu.add_separator()
        self.recent_menu.add_command(label="Clear History", command=self._clear_history)

    def _clear_history(self):
        self.recent_history = []
        try:
            if CONFIG_PATH.exists():
                CONFIG_PATH.unlink()
        except Exception:
            pass
        self._refresh_recent_menu()

    def _open_history_item(self, item: dict):
        kind = item["kind"]
        if kind == "file":
            self.left_file_var.set(item["left"])
            self.right_file_var.set(item["right"])
            self.notebook.select(self.file_tab)
            self.run_file_diff()
        elif kind == "dir":
            self.left_dir_var.set(item["left"])
            self.right_dir_var.set(item["right"])
            self.notebook.select(self.folder_tab)
            self.run_folder_diff()
        elif kind == "img":
            self.left_img_var.set(item["left"])
            self.right_img_var.set(item["right"])
            self.notebook.select(self.image_tab)
            self.run_image_diff()

    # =========================================================================
    # MENU BAR & THEME MANAGEMENT
    # =========================================================================
    def _build_menu_bar(self):
        self.menubar = tk.Menu(self)
        self.config(menu=self.menubar)

        file_menu = tk.Menu(self.menubar, tearoff=0)
        file_menu.add_command(label="Compare Active Tab", command=self._recompare_active_tab, accelerator="Ctrl+R")
        file_menu.add_command(label="Save Left Pane File...", command=lambda: self.save_pane_file("left"))
        file_menu.add_command(label="Save Right Pane File...", command=lambda: self.save_pane_file("right"))
        file_menu.add_separator()

        self.recent_menu = tk.Menu(file_menu, tearoff=0)
        file_menu.add_cascade(label="Recent Comparisons", menu=self.recent_menu)
        self._refresh_recent_menu()

        file_menu.add_separator()
        file_menu.add_command(label="Export HTML Diff Report...", command=self.export_html_diff)
        file_menu.add_command(label="Export Folder CSV Report...", command=self.export_folder_csv)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.destroy)
        self.menubar.add_cascade(label="File", menu=file_menu)

        view_menu = tk.Menu(self.menubar, tearoff=0)
        self.theme_var = tk.StringVar(value="dark")
        view_menu.add_radiobutton(
            label="Dark Theme", variable=self.theme_var, value="dark",
            command=lambda: self._apply_theme("dark")
        )
        view_menu.add_radiobutton(
            label="Light Theme", variable=self.theme_var, value="light",
            command=lambda: self._apply_theme("light")
        )
        view_menu.add_separator()
        view_menu.add_command(label="Toggle Dark / Light Theme", command=self.toggle_theme, accelerator="Ctrl+T")
        self.menubar.add_cascade(label="View", menu=view_menu)

    def toggle_theme(self):
        new_mode = "light" if self.current_theme == "dark" else "dark"
        self.theme_var.set(new_mode)
        self._apply_theme(new_mode)

    def _apply_theme(self, mode: str):
        self.current_theme = mode
        t = THEMES[mode]
        self.configure(bg=t["bg"])

        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TNotebook", background=t["panel"], borderwidth=0)
        style.configure("TNotebook.Tab", background=t["tab_bg"], foreground=t["tab_fg"], padding=[14, 6])
        style.map("TNotebook.Tab", background=[("selected", t["tab_sel"])], foreground=[("selected", "#ffffff")])
        style.configure("TFrame", background=t["bg"])
        style.configure("TButton", background=t["btn_bg"], foreground="#ffffff", padding=[10, 4], borderwidth=0)
        style.map("TButton", background=[("active", t["btn_active"])])
        style.configure("TEntry", fieldbackground=t["entry_bg"], foreground=t["entry_fg"])
        style.configure("Treeview", background=t["panel"], foreground=t["fg"], fieldbackground=t["panel"], rowheight=24)
        style.configure("Treeview.Heading", background=t["heading"], foreground=t["fg"], font=("Segoe UI", 9, "bold"))

        for lbl in (self.file_status, self.folder_summary_lbl, self.img_status_lbl):
            lbl.configure(bg=t["bg"], fg=t["status"])

        for lbl in (self.lbl_find, self.lbl_show, self.lbl_drag_hint, self.lbl_ignore, self.lbl_thresh, self.lbl_blend, self.lbl_zoom):
            lbl.configure(bg=t["bg"], fg=t["muted"])

        for cb in (self.chk_ws, self.chk_case, self.chk_blank, self.chk_deep, self.chk_overlay):
            cb.configure(bg=t["bg"], fg=t["fg"], selectcolor=t["panel"], activebackground=t["bg"])

        self.chk_same.configure(bg=t["bg"], fg=t["tree_same"], selectcolor=t["panel"], activebackground=t["bg"])
        self.chk_mod.configure(bg=t["bg"], fg=t["tree_mod"], selectcolor=t["panel"], activebackground=t["bg"])
        self.chk_left.configure(bg=t["bg"], fg=t["tree_left"], selectcolor=t["panel"], activebackground=t["bg"])
        self.chk_right.configure(bg=t["bg"], fg=t["tree_right"], selectcolor=t["panel"], activebackground=t["bg"])

        for widget in (self.left_text, self.right_text):
            widget.configure(bg=t["panel"], fg=t["fg"], insertbackground=t["fg"])
            widget.tag_configure("del_line", background=t["del_line"][0], foreground=t["del_line"][1])
            widget.tag_configure("del_inline", background=t["del_inline"][0], foreground=t["del_inline"][1])
            widget.tag_configure("add_line", background=t["add_line"][0], foreground=t["add_line"][1])
            widget.tag_configure("add_inline", background=t["add_inline"][0], foreground=t["add_inline"][1])
            widget.tag_configure("empty", background=t["empty"])
            widget.tag_configure("active_diff", background=t["active_diff"])
            widget.tag_configure("search_hit", background=t["search_hit"][0], foreground=t["search_hit"][1])
            widget.tag_configure("syn_kw", foreground=t["syn_kw"])
            widget.tag_configure("syn_str", foreground=t["syn_str"])
            widget.tag_configure("syn_com", foreground=t["syn_com"])
            widget.tag_configure("syn_num", foreground=t["syn_num"])
            widget.tag_configure("syn_fn", foreground=t["syn_fn"])

        for gutter in (self.left_gutter, self.right_gutter):
            gutter.configure(bg=t["bg"], fg=t["muted"])
            gutter.tag_configure("num", justify=tk.RIGHT)
            gutter.tag_configure("empty", background=t["empty"])

        self.minimap_canvas.configure(bg=t["panel"])
        self._redraw_minimap()

        self.tree.tag_configure("modified", foreground=t["tree_mod"])
        self.tree.tag_configure("left_only", foreground=t["tree_left"])
        self.tree.tag_configure("right_only", foreground=t["tree_right"])
        self.tree.tag_configure("same", foreground=t["tree_same"])

        for img_lbl in (self.lbl_img1, self.lbl_img2, self.lbl_diff):
            img_lbl.configure(bg=t["panel"], fg=t["muted"])

        if hasattr(self, "theme_btn"):
            self.theme_btn.configure(text="Light Mode" if mode == "dark" else "Dark Mode")

    # =========================================================================
    # UI CONSTRUCTION & SHORTCUTS
    # =========================================================================
    def _build_ui(self):
        top_bar = ttk.Frame(self, padding=(8, 4))
        top_bar.pack(fill=tk.X)

        self.lbl_drag_hint = tk.Label(
            top_bar,
            text="Tip: Drag & drop files/folders onto panes, or paste text directly for Clipboard Diff Mode.",
            font=("Segoe UI", 9),
        )
        self.lbl_drag_hint.pack(side=tk.LEFT)

        self.theme_btn = ttk.Button(top_bar, text="Light Mode", command=self.toggle_theme)
        self.theme_btn.pack(side=tk.RIGHT)

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))

        self.file_tab = ttk.Frame(self.notebook)
        self.folder_tab = ttk.Frame(self.notebook)
        self.image_tab = ttk.Frame(self.notebook)

        self.notebook.add(self.file_tab, text="  File Compare  ")
        self.notebook.add(self.folder_tab, text="  Folder Sync / Compare  ")
        self.notebook.add(self.image_tab, text="  Image Compare  ")

        self._build_file_tab()
        self._build_folder_tab()
        self._build_image_tab()

    def _bind_shortcuts(self):
        self.bind("<F3>", lambda e: self.find_next())
        self.bind("<Control-f>", lambda e: self._focus_search())
        self.bind("<Alt-Down>", lambda e: self.jump_diff(1))
        self.bind("<Alt-Up>", lambda e: self.jump_diff(-1))
        self.bind("<Control-r>", lambda e: self._recompare_active_tab())
        self.bind("<Control-t>", lambda e: self.toggle_theme())
        self.bind("<Control-s>", lambda e: self._save_focused_pane())
        
    def _save_focused_pane(self):
        side = "right" if self.focus_get() == self.right_text else "left"
        self.save_pane_file(side)

    def _recompare_active_tab(self):
        idx = self.notebook.index(self.notebook.select())
        if idx == 0:
            self.run_file_diff()
        elif idx == 1:
            self.run_folder_diff()
        else:
            self.run_image_diff()

    def _focus_search(self):
        self.notebook.select(self.file_tab)
        self.search_entry.focus_set()
        self.search_entry.select_range(0, tk.END)

    # =========================================================================
    # TAB 1: FILE COMPARE (WITH CHUNK MERGING, MINIMAP, SYNTAX & CLIPBOARD MODE)
    # =========================================================================
    def _build_file_tab(self):
        ctrl = ttk.Frame(self.file_tab, padding=8)
        ctrl.pack(fill=tk.X)

        self.left_file_var = tk.StringVar()
        self.right_file_var = tk.StringVar()

        ttk.Button(ctrl, text="Left File...", command=lambda: self._pick_file(self.left_file_var)).pack(side=tk.LEFT)
        ttk.Entry(ctrl, textvariable=self.left_file_var, width=32).pack(side=tk.LEFT, padx=(4, 10))

        ttk.Button(ctrl, text="Right File...", command=lambda: self._pick_file(self.right_file_var)).pack(side=tk.LEFT)
        ttk.Entry(ctrl, textvariable=self.right_file_var, width=32).pack(side=tk.LEFT, padx=(4, 10))

        ttk.Button(ctrl, text="Compare", command=self.run_file_diff).pack(side=tk.LEFT, padx=3)
        ttk.Button(ctrl, text="Clipboard Diff", command=self.run_clipboard_diff).pack(side=tk.LEFT, padx=3)
        ttk.Button(ctrl, text="Prev Diff", command=lambda: self.jump_diff(-1)).pack(side=tk.LEFT, padx=3)
        ttk.Button(ctrl, text="Next Diff", command=lambda: self.jump_diff(1)).pack(side=tk.LEFT, padx=3)
        ttk.Button(ctrl, text="Export HTML", command=self.export_html_diff).pack(side=tk.RIGHT, padx=4)

        sub_ctrl = ttk.Frame(self.file_tab, padding=(8, 0, 8, 6))
        sub_ctrl.pack(fill=tk.X)

        self.ignore_ws_var = tk.BooleanVar(value=False)
        self.chk_ws = tk.Checkbutton(
            sub_ctrl, text="Ignore Whitespace", variable=self.ignore_ws_var, command=self.run_file_diff
        )
        self.chk_ws.pack(side=tk.LEFT)

        self.ignore_case_var = tk.BooleanVar(value=False)
        self.chk_case = tk.Checkbutton(
            sub_ctrl, text="Ignore Case", variable=self.ignore_case_var, command=self.run_file_diff
        )
        self.chk_case.pack(side=tk.LEFT, padx=(6, 0))

        self.ignore_blank_var = tk.BooleanVar(value=False)
        self.chk_blank = tk.Checkbutton(
            sub_ctrl, text="Ignore Blank Lines", variable=self.ignore_blank_var, command=self.run_file_diff
        )
        self.chk_blank.pack(side=tk.LEFT, padx=(6, 0))

        ttk.Button(sub_ctrl, text="Copy Chunk ->", command=lambda: self.merge_active_chunk("L2R")).pack(side=tk.LEFT, padx=(12, 2))
        ttk.Button(sub_ctrl, text="<- Copy Chunk", command=lambda: self.merge_active_chunk("R2L")).pack(side=tk.LEFT, padx=2)
        ttk.Button(sub_ctrl, text="Save Left", command=lambda: self.save_pane_file("left")).pack(side=tk.LEFT, padx=(10, 2))
        ttk.Button(sub_ctrl, text="Save Right", command=lambda: self.save_pane_file("right")).pack(side=tk.LEFT, padx=2)

        self.lbl_find = tk.Label(sub_ctrl, text="Find:")
        self.lbl_find.pack(side=tk.LEFT, padx=(12, 4))
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(sub_ctrl, textvariable=self.search_var, width=18)
        self.search_entry.pack(side=tk.LEFT)
        self.search_entry.bind("<Return>", lambda e: self.find_next())
        ttk.Button(sub_ctrl, text="Next", command=self.find_next).pack(side=tk.LEFT, padx=4)

        self.file_status = tk.Label(sub_ctrl, text="Ready (Supports TXT, Code, JSON, DOCX, PDF, XLSX, CSV, ZIP)", font=("Segoe UI", 9))
        self.file_status.pack(side=tk.RIGHT)

        pane_frame = ttk.Frame(self.file_tab)
        pane_frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))

        self.v_scroll = ttk.Scrollbar(pane_frame, orient=tk.VERTICAL, command=self._on_vscroll)
        self.v_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        # Diff Minimap Overview Canvas next to scrollbar
        self.minimap_canvas = tk.Canvas(pane_frame, width=16, highlightthickness=0, cursor="hand2")
        self.minimap_canvas.pack(side=tk.RIGHT, fill=tk.Y, padx=(2, 2))
        self.minimap_canvas.bind("<Button-1>", self._on_minimap_click)
        self.minimap_canvas.bind("<Configure>", lambda e: self._redraw_minimap())

        left_box = ttk.Frame(pane_frame)
        left_box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        right_box = ttk.Frame(pane_frame)
        right_box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(4, 0))

        self.left_gutter = tk.Text(left_box, width=6, padx=4, takefocus=0, bd=0, state=tk.DISABLED, font=("Consolas", 10))
        self.left_gutter.pack(side=tk.LEFT, fill=tk.Y)

        self.left_text = tk.Text(left_box, wrap=tk.NONE, undo=True, bd=0, font=("Consolas", 10))
        self.left_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.right_gutter = tk.Text(right_box, width=6, padx=4, takefocus=0, bd=0, state=tk.DISABLED, font=("Consolas", 10))
        self.right_gutter.pack(side=tk.LEFT, fill=tk.Y)

        self.right_text = tk.Text(right_box, wrap=tk.NONE, undo=True, bd=0, font=("Consolas", 10))
        self.right_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        left_hscroll = ttk.Scrollbar(left_box, orient=tk.HORIZONTAL, command=self._on_hscroll)
        left_hscroll.pack(side=tk.BOTTOM, fill=tk.X)
        right_hscroll = ttk.Scrollbar(right_box, orient=tk.HORIZONTAL, command=self._on_hscroll)
        right_hscroll.pack(side=tk.BOTTOM, fill=tk.X)

        self.left_text.configure(yscrollcommand=self._sync_yview_from_left, xscrollcommand=left_hscroll.set)
        self.right_text.configure(yscrollcommand=self._sync_yview_from_right, xscrollcommand=right_hscroll.set)
        self.left_gutter.configure(yscrollcommand=self._sync_yview_from_left)
        self.right_gutter.configure(yscrollcommand=self._sync_yview_from_right)

        for widget in (self.left_text, self.right_text, self.left_gutter, self.right_gutter):
            widget.bind("<MouseWheel>", self._on_mousewheel)
            widget.bind("<Button-4>", self._on_mousewheel)
            widget.bind("<Button-5>", self._on_mousewheel)

    def _on_vscroll(self, *args):
        for w in (self.left_text, self.right_text, self.left_gutter, self.right_gutter):
            w.yview(*args)

    def _on_hscroll(self, *args):
        self.left_text.xview(*args)
        self.right_text.xview(*args)

    def _sync_yview_from_left(self, first, last):
        if self._syncing_scroll:
            return
        self._syncing_scroll = True
        try:
            self.v_scroll.set(first, last)
            for w in (self.right_text, self.left_gutter, self.right_gutter):
                w.yview_moveto(first)
        finally:
            self._syncing_scroll = False

    def _sync_yview_from_right(self, first, last):
        if self._syncing_scroll:
            return
        self._syncing_scroll = True
        try:
            self.v_scroll.set(first, last)
            for w in (self.left_text, self.left_gutter, self.right_gutter):
                w.yview_moveto(first)
        finally:
            self._syncing_scroll = False

    def _on_mousewheel(self, event):
        delta = -1 if (getattr(event, "delta", 0) > 0 or getattr(event, "num", 0) == 4) else 1
        for w in (self.left_text, self.right_text, self.left_gutter, self.right_gutter):
            w.yview_scroll(delta * 3, "units")
        return "break"

    def _pick_file(self, target_var: tk.StringVar):
        path = filedialog.askopenfilename(title="Select File")
        if path:
            target_var.set(path)
            if self.left_file_var.get() and self.right_file_var.get():
                self.run_file_diff()

    def _extract_lines(self, path_str: str) -> list[str]:
        p = Path(path_str)
        ext = p.suffix.lower()
        try:
            if ext == ".pdf":
                reader = PdfReader(str(p))
                lines = []
                for idx, page in enumerate(reader.pages, 1):
                    lines.append(f"--- [Page {idx}] ---")
                    lines.extend((page.extract_text() or "").splitlines())
                return lines
            elif ext == ".docx":
                if not HAS_DOCX:
                    return ["[Install 'python-docx' to extract .docx text: pip install python-docx]"]
                doc = docx.Document(str(p))
                lines = []
                for para in doc.paragraphs:
                    if para.text.strip():
                        lines.append(para.text)
                for t_idx, table in enumerate(doc.tables, 1):
                    lines.append(f"--- [Table {t_idx}] ---")
                    for row in table.rows:
                        lines.append(" | ".join(cell.text.strip() for cell in row.cells))
                return lines
            elif ext == ".json":
                raw = p.read_text(encoding="utf-8", errors="replace")
                parsed = json.loads(raw)
                return json.dumps(parsed, indent=2, sort_keys=True).splitlines()
            elif ext == ".zip":
                lines = [f"--- [ZIP Archive Contents: {p.name}] ---"]
                with zipfile.ZipFile(str(p), "r") as zf:
                    for info in sorted(zf.infolist(), key=lambda x: x.filename):
                        lines.append(f"{info.filename}  ({info.file_size:,} bytes | CRC: {info.CRC:#010x})")
                return lines
            elif ext in {".xlsx", ".xls"}:
                sheets = pd.read_excel(str(p), sheet_name=None)
                lines = []
                for name, df in sheets.items():
                    lines.append(f"=== [Sheet: {name}] ===")
                    lines.extend(df.to_csv(index=False).splitlines())
                return lines
            elif ext == ".csv":
                df = pd.read_csv(str(p))
                return df.to_csv(index=False).splitlines()
            else:
                return p.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception as exc:
            return [f"[Error reading {p.name}: {exc}]"]

    def _normalize_line(self, line: str) -> str:
        s = line.rstrip() if self.ignore_ws_var.get() else line
        if self.ignore_case_var.get():
            s = s.lower()
        return s

    def _extract_unpadded_pane_lines(self, widget: tk.Text) -> list[str]:
        total_lines = int(widget.index("end-1c").split(".")[0])
        lines = []
        for row in range(1, total_lines + 1):
            if "empty" not in widget.tag_names(f"{row}.0"):
                lines.append(widget.get(f"{row}.0", f"{row}.end"))
        return lines

    def run_clipboard_diff(self):
        """Compares raw text already typed or pasted inside Left and Right text panes."""
        raw1 = self._extract_unpadded_pane_lines(self.left_text)
        raw2 = self._extract_unpadded_pane_lines(self.right_text)
        if not any(raw1) and not any(raw2):
            messagebox.showinfo(
                "Clipboard Diff",
                "Paste or type text into the Left and Right panes first, then click Clipboard Diff.",
            )
            return
        self._compute_and_render_diff(raw1, raw2, f1="", f2="", is_clipboard=True)

    def run_file_diff(self):
        f1, f2 = self.left_file_var.get().strip(), self.right_file_var.get().strip()
        if not f1 or not f2:
            # Fallback to clipboard diff if panes already contain manual text
            if self.left_text.get("1.0", "end-1c").strip() or self.right_text.get("1.0", "end-1c").strip():
                self.run_clipboard_diff()
            else:
                messagebox.showwarning("Missing Files", "Select both Left and Right files (or paste text and click Clipboard Diff).")
            return

        raw1 = self._extract_lines(f1)
        raw2 = self._extract_lines(f2)
        self._save_history_entry("file", f1, f2)
        self._compute_and_render_diff(raw1, raw2, f1=f1, f2=f2, is_clipboard=False)

    def _compute_and_render_diff(self, raw1: list[str], raw2: list[str], f1: str, f2: str, is_clipboard: bool):
        if self.ignore_blank_var.get():
            raw1 = [ln for ln in raw1 if ln.strip()]
            raw2 = [ln for ln in raw2 if ln.strip()]

        self.last_lines1 = raw1
        self.last_lines2 = raw2

        cmp1 = [self._normalize_line(l) for l in raw1]
        cmp2 = [self._normalize_line(l) for l in raw2]

        matcher = difflib.SequenceMatcher(None, cmp1, cmp2, autojunk=False)
        opcodes = matcher.get_opcodes()

        for w in (self.left_gutter, self.right_gutter):
            w.configure(state=tk.NORMAL)
            w.delete("1.0", tk.END)
        for w in (self.left_text, self.right_text):
            w.delete("1.0", tk.END)

        self.diff_block_lines.clear()
        self.diff_chunks.clear()
        self.current_diff_idx = -1
        row_idx = 1
        added_count = deleted_count = modified_count = 0

        for tag, i1, i2, j1, j2 in opcodes:
            if tag == "equal":
                for k in range(i2 - i1):
                    self._insert_row(row_idx, str(i1 + k + 1), raw1[i1 + k], None,
                                     str(j1 + k + 1), raw2[j1 + k], None)
                    row_idx += 1
            elif tag == "delete":
                start_row = row_idx
                for k in range(i2 - i1):
                    self._insert_row(row_idx, str(i1 + k + 1), raw1[i1 + k], "del_line",
                                     "", "", "empty")
                    deleted_count += 1
                    row_idx += 1
                self.diff_block_lines.append((start_row, row_idx - 1))
                self.diff_chunks.append({"tag": tag, "i1": i1, "i2": i2, "j1": j1, "j2": j2, "rows": (start_row, row_idx - 1)})
            elif tag == "insert":
                start_row = row_idx
                for k in range(j2 - j1):
                    self._insert_row(row_idx, "", "", "empty",
                                     str(j1 + k + 1), raw2[j1 + k], "add_line")
                    added_count += 1
                    row_idx += 1
                self.diff_block_lines.append((start_row, row_idx - 1))
                self.diff_chunks.append({"tag": tag, "i1": i1, "i2": i2, "j1": j1, "j2": j2, "rows": (start_row, row_idx - 1)})
            elif tag == "replace":
                start_row = row_idx
                len1, len2 = i2 - i1, j2 - j1
                max_len = max(len1, len2)
                for k in range(max_len):
                    has_l, has_r = k < len1, k < len2
                    l_num = str(i1 + k + 1) if has_l else ""
                    r_num = str(j1 + k + 1) if has_r else ""
                    l_str = raw1[i1 + k] if has_l else ""
                    r_str = raw2[j1 + k] if has_r else ""
                    l_tag = "del_line" if has_l else "empty"
                    r_tag = "add_line" if has_r else "empty"

                    self._insert_row(row_idx, l_num, l_str, l_tag, r_num, r_str, r_tag)
                    if has_l and has_r:
                        self._highlight_inline_diff(row_idx, l_str, r_str)
                        modified_count += 1
                    elif has_l:
                        deleted_count += 1
                    else:
                        added_count += 1
                    row_idx += 1
                self.diff_block_lines.append((start_row, row_idx - 1))
                self.diff_chunks.append({"tag": tag, "i1": i1, "i2": i2, "j1": j1, "j2": j2, "rows": (start_row, row_idx - 1)})

        for w in (self.left_gutter, self.right_gutter):
            w.configure(state=tk.DISABLED)

        self._apply_syntax_highlighting(self.left_text, f1)
        self._apply_syntax_highlighting(self.right_text, f2)
        self.after_idle(self._redraw_minimap)

        ratio = matcher.ratio() * 100
        mode_tag = "Clipboard" if is_clipboard else "File"
        self.file_status.configure(
            text=f"[{mode_tag}] Similarity: {ratio:.1f}% | Blocks: {len(self.diff_block_lines)} "
                 f"(+{added_count} / -{deleted_count} / ~{modified_count})"
        )
        if self.diff_block_lines:
            self.jump_diff(1)

    def _insert_row(self, row_idx: int, l_num: str, l_str: str, l_tag: str | None,
                    r_num: str, r_str: str, r_tag: str | None):
        self.left_gutter.insert(tk.END, f"{l_num}\n", ("num", l_tag) if l_tag == "empty" else ("num",))
        self.right_gutter.insert(tk.END, f"{r_num}\n", ("num", r_tag) if r_tag == "empty" else ("num",))
        self.left_text.insert(tk.END, f"{l_str}\n", (l_tag,) if l_tag else ())
        self.right_text.insert(tk.END, f"{r_str}\n", (r_tag,) if r_tag else ())

    def _highlight_inline_diff(self, row_idx: int, s1: str, s2: str):
        c_matcher = difflib.SequenceMatcher(None, s1, s2, autojunk=False)
        for tag, i1, i2, j1, j2 in c_matcher.get_opcodes():
            if tag in ("replace", "delete") and i2 > i1:
                self.left_text.tag_add("del_inline", f"{row_idx}.{i1}", f"{row_idx}.{i2}")
            if tag in ("replace", "insert") and j2 > j1:
                self.right_text.tag_add("add_inline", f"{row_idx}.{j1}", f"{row_idx}.{j2}")

    # =========================================================================
    # SYNTAX HIGHLIGHTING (PYGMENTS)
    # =========================================================================
    def _apply_syntax_highlighting(self, widget: tk.Text, filename: str):
        if not HAS_PYGMENTS or not filename:
            return
        content = widget.get("1.0", "end-1c")
        if len(content) > 250_000:
            return  # Skip huge files to keep UI snappy
        try:
            lexer = guess_lexer_for_filename(filename, content)
        except Exception:
            return

        line = 1
        col = 0
        for ttype, value in lex(content, lexer):
            tag = None
            if ttype in Token.Keyword:
                tag = "syn_kw"
            elif ttype in Token.Literal.String:
                tag = "syn_str"
            elif ttype in Token.Comment:
                tag = "syn_com"
            elif ttype in Token.Literal.Number:
                tag = "syn_num"
            elif ttype in Token.Name.Function or ttype in Token.Name.Class:
                tag = "syn_fn"

            parts = value.split("\n")
            for idx, part in enumerate(parts):
                if idx > 0:
                    line += 1
                    col = 0
                if part and tag:
                    widget.tag_add(tag, f"{line}.{col}", f"{line}.{col + len(part)}")
                col += len(part)

    # =========================================================================
    # DIFF MINIMAP OVERVIEW CANVAS
    # =========================================================================
    def _redraw_minimap(self):
        if not hasattr(self, "minimap_canvas"):
            return
        c = self.minimap_canvas
        c.delete("all")
        total_lines = int(self.left_text.index("end-1c").split(".")[0])
        if total_lines <= 1 or not self.diff_chunks:
            return
        w = max(c.winfo_width(), 16)
        h = max(c.winfo_height(), 100)
        t = THEMES[self.current_theme]

        for chunk in self.diff_chunks:
            r1, r2 = chunk["rows"]
            y1 = (r1 / total_lines) * h
            y2 = max(((r2 + 1) / total_lines) * h, y1 + 3)
            if chunk["tag"] == "delete":
                color = t["del_inline"][0]
            elif chunk["tag"] == "insert":
                color = t["add_inline"][0]
            else:
                color = t["tree_mod"]
            c.create_rectangle(2, y1, w - 2, y2, fill=color, outline="")

    def _on_minimap_click(self, event):
        h = max(self.minimap_canvas.winfo_height(), 1)
        frac = min(max(event.y / h, 0.0), 1.0)
        for w in (self.left_text, self.right_text, self.left_gutter, self.right_gutter):
            w.yview_moveto(frac)

    # =========================================================================
    # INTERACTIVE CHUNK MERGING & SAVING
    # =========================================================================
    def merge_active_chunk(self, direction: str):
        """Copies the currently highlighted diff chunk between Left and Right."""
        if self.current_diff_idx < 0 or self.current_diff_idx >= len(self.diff_chunks):
            messagebox.showinfo("Merge Chunk", "Navigate to a diff block first using Next Diff / Prev Diff.")
            return

        chunk = self.diff_chunks[self.current_diff_idx]
        i1, i2, j1, j2 = chunk["i1"], chunk["i2"], chunk["j1"], chunk["j2"]

        if direction == "L2R":
            new_r = list(self.last_lines2)
            new_r[j1:j2] = self.last_lines1[i1:i2]
            self.last_lines2 = new_r
        else:
            new_l = list(self.last_lines1)
            new_l[i1:i2] = self.last_lines2[j1:j2]
            self.last_lines1 = new_l

        prev_idx = self.current_diff_idx
        self._compute_and_render_diff(
            self.last_lines1,
            self.last_lines2,
            f1=self.left_file_var.get().strip(),
            f2=self.right_file_var.get().strip(),
            is_clipboard=not bool(self.left_file_var.get().strip() and self.right_file_var.get().strip()),
        )
        if self.diff_block_lines:
            self.current_diff_idx = min(prev_idx, len(self.diff_block_lines) - 1)
            self._highlight_current_diff_block()

    def save_pane_file(self, side: str):
        """Saves either the Left or Right pane content back to disk (or Save As)."""
        lines = self.last_lines1 if side == "left" else self.last_lines2
        target_var = self.left_file_var if side == "left" else self.right_file_var
        path_str = target_var.get().strip()

        if not path_str or Path(path_str).suffix.lower() in {".pdf", ".docx", ".xlsx", ".xls", ".zip"}:
            path_str = filedialog.asksaveasfilename(
                title=f"Save {side.capitalize()} Pane As",
                defaultextension=".txt",
                filetypes=[("Text / Code Files", "*.*")],
            )
            if not path_str:
                return
            target_var.set(path_str)

        try:
            Path(path_str).write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
            self.file_status.configure(text=f"Saved {side.capitalize()} file: {Path(path_str).name}")
        except Exception as exc:
            messagebox.showerror("Save Error", f"Failed to save file:\n{exc}")

    def jump_diff(self, direction: int):
        if not self.diff_block_lines:
            return
        self.current_diff_idx = (self.current_diff_idx + direction) % len(self.diff_block_lines)
        self._highlight_current_diff_block()

    def _highlight_current_diff_block(self):
        start_line, end_line = self.diff_block_lines[self.current_diff_idx]
        for w in (self.left_text, self.right_text):
            w.tag_remove("active_diff", "1.0", tk.END)
            w.tag_add("active_diff", f"{start_line}.0", f"{end_line + 1}.0")
            w.see(f"{max(1, start_line - 3)}.0")

    def find_next(self):
        query = self.search_var.get()
        if not query:
            return
        for w in (self.left_text, self.right_text):
            w.tag_remove("search_hit", "1.0", tk.END)
            idx = "1.0"
            while True:
                idx = w.search(query, idx, nocase=True, stopindex=tk.END)
                if not idx:
                    break
                end_idx = f"{idx}+{len(query)}c"
                w.tag_add("search_hit", idx, end_idx)
                idx = end_idx
        first_hit = self.left_text.tag_ranges("search_hit") or self.right_text.tag_ranges("search_hit")
        if first_hit:
            self.left_text.see(first_hit[0])
            self.right_text.see(first_hit[0])

    def export_html_diff(self):
        f1, f2 = self.left_file_var.get().strip(), self.right_file_var.get().strip()
        if not self.last_lines1 and not self.last_lines2:
            messagebox.showwarning("No Data", "Run a file or clipboard comparison first before exporting.")
            return
        save_path = filedialog.asksaveasfilename(
            title="Save HTML Diff Report", defaultextension=".html", filetypes=[("HTML files", "*.html")]
        )
        if not save_path:
            return
        html = difflib.HtmlDiff(wrapcolumn=90).make_file(
            self.last_lines1, self.last_lines2,
            fromdesc=Path(f1).name if f1 else "Left Pane",
            todesc=Path(f2).name if f2 else "Right Pane",
        )
        Path(save_path).write_text(html, encoding="utf-8")
        messagebox.showinfo("Exported", f"HTML diff report saved to:\n{save_path}")

# =========================================================================
    # TAB 2: FOLDER SYNC / COMPARE (IGNORE FILTERS, THREADING, MIRROR & DELETE)
    # =========================================================================
    def _build_folder_tab(self):
        ctrl = ttk.Frame(self.folder_tab, padding=8)
        ctrl.pack(fill=tk.X)

        self.left_dir_var = tk.StringVar()
        self.right_dir_var = tk.StringVar()

        ttk.Button(ctrl, text="Left Folder...", command=lambda: self._pick_dir(self.left_dir_var)).pack(side=tk.LEFT)
        ttk.Entry(ctrl, textvariable=self.left_dir_var, width=32).pack(side=tk.LEFT, padx=(4, 10))

        ttk.Button(ctrl, text="Right Folder...", command=lambda: self._pick_dir(self.right_dir_var)).pack(side=tk.LEFT)
        ttk.Entry(ctrl, textvariable=self.right_dir_var, width=32).pack(side=tk.LEFT, padx=(4, 10))

        self.deep_hash_var = tk.BooleanVar(value=False)
        self.chk_deep = tk.Checkbutton(ctrl, text="Deep SHA-256", variable=self.deep_hash_var)
        self.chk_deep.pack(side=tk.LEFT, padx=4)

        ttk.Button(ctrl, text="Scan Folders", command=self.run_folder_diff).pack(side=tk.LEFT, padx=4)
        ttk.Button(ctrl, text="Sync L -> R", command=lambda: self.sync_selected("L2R")).pack(side=tk.LEFT, padx=2)
        ttk.Button(ctrl, text="Sync R -> L", command=lambda: self.sync_selected("R2L")).pack(side=tk.LEFT, padx=2)
        ttk.Button(ctrl, text="Mirror L -> R", command=lambda: self.mirror_folders("L2R")).pack(side=tk.LEFT, padx=2)
        ttk.Button(ctrl, text="Export CSV", command=self.export_folder_csv).pack(side=tk.RIGHT, padx=4)

        filter_bar = ttk.Frame(self.folder_tab, padding=(8, 0, 8, 6))
        filter_bar.pack(fill=tk.X)

        self.lbl_show = tk.Label(filter_bar, text="Show:")
        self.lbl_show.pack(side=tk.LEFT, padx=(0, 6))

        self.show_same_var = tk.BooleanVar(value=True)
        self.show_mod_var = tk.BooleanVar(value=True)
        self.show_left_var = tk.BooleanVar(value=True)
        self.show_right_var = tk.BooleanVar(value=True)

        self.chk_same = tk.Checkbutton(filter_bar, text="Identical", variable=self.show_same_var, command=self._refresh_folder_tree)
        self.chk_same.pack(side=tk.LEFT, padx=4)
        self.chk_mod = tk.Checkbutton(filter_bar, text="Modified", variable=self.show_mod_var, command=self._refresh_folder_tree)
        self.chk_mod.pack(side=tk.LEFT, padx=4)
        self.chk_left = tk.Checkbutton(filter_bar, text="Left Only", variable=self.show_left_var, command=self._refresh_folder_tree)
        self.chk_left.pack(side=tk.LEFT, padx=4)
        self.chk_right = tk.Checkbutton(filter_bar, text="Right Only", variable=self.show_right_var, command=self._refresh_folder_tree)
        self.chk_right.pack(side=tk.LEFT, padx=4)

        self.lbl_ignore = tk.Label(filter_bar, text="Ignore Patterns:")
        self.lbl_ignore.pack(side=tk.LEFT, padx=(14, 4))
        self.ignore_patterns_var = tk.StringVar(value=".git, __pycache__, node_modules, *.tmp, .DS_Store")
        ttk.Entry(filter_bar, textvariable=self.ignore_patterns_var, width=38).pack(side=tk.LEFT)

        self.folder_progress = ttk.Progressbar(filter_bar, mode="indeterminate", length=110)
        self.folder_progress.pack(side=tk.RIGHT, padx=(8, 0))

        self.folder_summary_lbl = tk.Label(filter_bar, text="Ready", font=("Segoe UI", 9))
        self.folder_summary_lbl.pack(side=tk.RIGHT)

        cols = ("rel_path", "status", "left_size", "right_size", "left_mod", "right_mod")
        self.tree = ttk.Treeview(self.folder_tab, columns=cols, show="headings", selectmode="extended")
        headers = {
            "rel_path": ("Relative File Path", 460),
            "status": ("Status", 140),
            "left_size": ("Left Size", 110),
            "right_size": ("Right Size", 110),
            "left_mod": ("Left Modified", 160),
            "right_mod": ("Right Modified", 160),
        }
        for col, (text, width) in headers.items():
            self.tree.heading(col, text=text, command=lambda c=col: self._sort_tree(c, False))
            self.tree.column(col, width=width, anchor=tk.W if col in ("rel_path", "status") else tk.E)

        tree_scroll = ttk.Scrollbar(self.folder_tab, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(8, 0), pady=(0, 8))
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 8), pady=(0, 8))

        self.tree.bind("<Double-1>", self._open_selected_folder_diff)

        # Right-click context menu for Folder Sync
        self.tree_menu = tk.Menu(self, tearoff=0)
        self.tree_menu.add_command(label="Compare Files Side-by-Side", command=lambda: self._open_selected_folder_diff(None))
        self.tree_menu.add_separator()
        self.tree_menu.add_command(label="Copy Left -> Right", command=lambda: self.sync_selected("L2R"))
        self.tree_menu.add_command(label="Copy Right -> Left", command=lambda: self.sync_selected("R2L"))
        self.tree_menu.add_separator()
        self.tree_menu.add_command(label="Delete Selected Orphan File(s)", command=self.delete_selected_orphans)
        self.tree.bind("<Button-3>", self._show_tree_context_menu)

    def _show_tree_context_menu(self, event):
        row = self.tree.identify_row(event.y)
        if row:
            if row not in self.tree.selection():
                self.tree.selection_set(row)
            self.tree_menu.tk_popup(event.x_root, event.y_root)

    def _pick_dir(self, target_var: tk.StringVar):
        path = filedialog.askdirectory(title="Select Folder")
        if path:
            target_var.set(path)
            if self.left_dir_var.get() and self.right_dir_var.get():
                self.run_folder_diff()

    @staticmethod
    def _sha256(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    @staticmethod
    def _fmt_meta(path: Path) -> tuple[str, str]:
        st = path.stat()
        size_str = f"{st.st_size:,} B"
        mod_str = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        return size_str, mod_str

    def _is_ignored(self, rel_path: Path, patterns: list[str]) -> bool:
        parts = rel_path.parts
        name = rel_path.name
        for pat in patterns:
            if not pat:
                continue
            if fnmatch.fnmatch(name, pat) or any(fnmatch.fnmatch(part, pat) for part in parts):
                return True
        return False

    def run_folder_diff(self):
        if self._folder_scan_running:
            return
        d1, d2 = Path(self.left_dir_var.get().strip()), Path(self.right_dir_var.get().strip())
        if not d1.is_dir() or not d2.is_dir():
            messagebox.showwarning("Invalid Folders", "Select two valid folders first.")
            return

        self._save_history_entry("dir", str(d1), str(d2))
        patterns = [p.strip() for p in self.ignore_patterns_var.get().split(",") if p.strip()]
        deep_hash = self.deep_hash_var.get()

        self._folder_scan_running = True
        self.folder_progress.start(12)
        self.folder_summary_lbl.configure(text="Scanning folders in background...")

        def worker():
            files1 = {
                p.relative_to(d1): p
                for p in d1.rglob("*")
                if p.is_file() and not self._is_ignored(p.relative_to(d1), patterns)
            }
            files2 = {
                p.relative_to(d2): p
                for p in d2.rglob("*")
                if p.is_file() and not self._is_ignored(p.relative_to(d2), patterns)
            }
            all_rel = sorted(set(files1.keys()) | set(files2.keys()))
            records = []
            counts = {"same": 0, "modified": 0, "left_only": 0, "right_only": 0}

            for rel in all_rel:
                in_l, in_r = rel in files1, rel in files2
                if in_l and not in_r:
                    l_sz, l_mod = self._fmt_meta(files1[rel])
                    records.append(((str(rel), "Left Only", l_sz, "-", l_mod, "-"), "left_only"))
                    counts["left_only"] += 1
                elif in_r and not in_l:
                    r_sz, r_mod = self._fmt_meta(files2[rel])
                    records.append(((str(rel), "Right Only", "-", r_sz, "-", r_mod), "right_only"))
                    counts["right_only"] += 1
                else:
                    p1, p2 = files1[rel], files2[rel]
                    l_sz, l_mod = self._fmt_meta(p1)
                    r_sz, r_mod = self._fmt_meta(p2)
                    if deep_hash:
                        identical = (p1.stat().st_size == p2.stat().st_size) and (self._sha256(p1) == self._sha256(p2))
                    else:
                        identical = filecmp.cmp(str(p1), str(p2), shallow=False)

                    if identical:
                        records.append(((str(rel), "Identical", l_sz, r_sz, l_mod, r_mod), "same"))
                        counts["same"] += 1
                    else:
                        records.append(((str(rel), "Modified", l_sz, r_sz, l_mod, r_mod), "modified"))
                        counts["modified"] += 1

            self.after(0, lambda: self._finish_folder_scan(records, counts))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_folder_scan(self, records, counts):
        self._folder_scan_running = False
        self.folder_progress.stop()
        self.folder_records = records
        self._refresh_folder_tree()
        self.folder_summary_lbl.configure(
            text=f"Total: {len(records)} | Identical: {counts['same']} | "
                 f"Modified: {counts['modified']} | Left Only: {counts['left_only']} | Right Only: {counts['right_only']}"
        )

    def _refresh_folder_tree(self):
        self.tree.delete(*self.tree.get_children())
        allowed = set()
        if self.show_same_var.get():
            allowed.add("same")
        if self.show_mod_var.get():
            allowed.add("modified")
        if self.show_left_var.get():
            allowed.add("left_only")
        if self.show_right_var.get():
            allowed.add("right_only")

        for values, tag in self.folder_records:
            if tag in allowed:
                self.tree.insert("", tk.END, values=values, tags=(tag,))

    def _sort_tree(self, col: str, reverse: bool):
        items = [(self.tree.set(k, col), k) for k in self.tree.get_children("")]
        items.sort(reverse=reverse)
        for index, (_, k) in enumerate(items):
            self.tree.move(k, "", index)
        self.tree.heading(col, command=lambda: self._sort_tree(col, not reverse))

    def _open_selected_folder_diff(self, _event):
        sel = self.tree.selection()
        if not sel:
            return
        rel_path = self.tree.item(sel[0], "values")[0]
        p1 = Path(self.left_dir_var.get()) / rel_path
        p2 = Path(self.right_dir_var.get()) / rel_path
        if p1.is_file() and p2.is_file():
            if p1.suffix.lower() in IMAGE_EXTS:
                self.left_img_var.set(str(p1))
                self.right_img_var.set(str(p2))
                self.notebook.select(self.image_tab)
                self.run_image_diff()
            else:
                self.left_file_var.set(str(p1))
                self.right_file_var.set(str(p2))
                self.notebook.select(self.file_tab)
                self.run_file_diff()
        else:
            messagebox.showinfo("Single-Sided File", "This file only exists in one folder.")

    def sync_selected(self, direction: str):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("No Selection", "Select one or more rows in the folder list to sync.")
            return
        d1, d2 = Path(self.left_dir_var.get()), Path(self.right_dir_var.get())
        copied = 0
        for item in sel:
            rel_path = self.tree.item(item, "values")[0]
            src = (d1 / rel_path) if direction == "L2R" else (d2 / rel_path)
            dst = (d2 / rel_path) if direction == "L2R" else (d1 / rel_path)
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                copied += 1
        messagebox.showinfo("Sync Complete", f"Copied {copied} file(s) ({direction}).")
        self.run_folder_diff()

    def mirror_folders(self, direction: str):
        """Mirrors Left folder into Right folder (copies new/modified and deletes Right-only orphans)."""
        if not self.folder_records:
            messagebox.showinfo("Mirror Folders", "Run a folder scan first.")
            return
        d1, d2 = Path(self.left_dir_var.get()), Path(self.right_dir_var.get())
        if not messagebox.askyesno(
            "Confirm Mirror (Left -> Right)",
            f"This will overwrite modified files in:\n{d2}\nand DELETE any Right-Only files not present in:\n{d1}\n\nContinue?"
        ):
            return

        copied = deleted = 0
        for values, tag in self.folder_records:
            rel_path = values[0]
            src, dst = d1 / rel_path, d2 / rel_path
            if tag in ("left_only", "modified") and src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                copied += 1
            elif tag == "right_only" and dst.is_file():
                dst.unlink()
                deleted += 1

        messagebox.showinfo("Mirror Complete", f"Copied/Updated: {copied} file(s)\nDeleted Orphans: {deleted} file(s)")
        self.run_folder_diff()

    def delete_selected_orphans(self):
        sel = self.tree.selection()
        if not sel:
            return
        d1, d2 = Path(self.left_dir_var.get()), Path(self.right_dir_var.get())
        targets = []
        for item in sel:
            rel_path, status = self.tree.item(item, "values")[:2]
            if status == "Left Only":
                targets.append(d1 / rel_path)
            elif status == "Right Only":
                targets.append(d2 / rel_path)

        if not targets:
            messagebox.showinfo("Delete Orphans", "Only 'Left Only' or 'Right Only' files can be deleted via this action.")
            return

        if messagebox.askyesno("Confirm Delete", f"Permanently delete {len(targets)} orphan file(s)?"):
            for p in targets:
                if p.is_file():
                    p.unlink()
            self.run_folder_diff()

    def export_folder_csv(self):
        if not self.folder_records:
            messagebox.showwarning("No Data", "Scan two folders first before exporting CSV.")
            return
        save_path = filedialog.asksaveasfilename(
            title="Save Folder Comparison CSV", defaultextension=".csv", filetypes=[("CSV files", "*.csv")]
        )
        if not save_path:
            return
        rows = [
            {
                "Relative Path": vals[0],
                "Status": vals[1],
                "Left Size": vals[2],
                "Right Size": vals[3],
                "Left Modified": vals[4],
                "Right Modified": vals[5],
            }
            for vals, _ in self.folder_records
        ]
        pd.DataFrame(rows).to_csv(save_path, index=False)
        messagebox.showinfo("Exported", f"Folder report saved to:\n{save_path}")

    # =========================================================================
    # TAB 3: IMAGE COMPARE (ONION-SKIN SLIDER, ZOOM, THRESHOLD & RED OVERLAY)
    # =========================================================================
    def _build_image_tab(self):
        ctrl = ttk.Frame(self.image_tab, padding=8)
        ctrl.pack(fill=tk.X)

        self.left_img_var = tk.StringVar()
        self.right_img_var = tk.StringVar()

        ttk.Button(ctrl, text="Left Image...", command=lambda: self._pick_img(self.left_img_var)).pack(side=tk.LEFT)
        ttk.Entry(ctrl, textvariable=self.left_img_var, width=30).pack(side=tk.LEFT, padx=(4, 10))

        ttk.Button(ctrl, text="Right Image...", command=lambda: self._pick_img(self.right_img_var)).pack(side=tk.LEFT)
        ttk.Entry(ctrl, textvariable=self.right_img_var, width=30).pack(side=tk.LEFT, padx=(4, 10))

        ttk.Button(ctrl, text="Compare Images", command=self.run_image_diff).pack(side=tk.LEFT, padx=4)

        self.img_status_lbl = tk.Label(ctrl, text="Supports PNG, JPG, BMP, WEBP, TIFF", font=("Segoe UI", 9))
        self.img_status_lbl.pack(side=tk.RIGHT)

        sub_ctrl = ttk.Frame(self.image_tab, padding=(8, 0, 8, 6))
        sub_ctrl.pack(fill=tk.X)

        self.lbl_thresh = tk.Label(sub_ctrl, text="Sensitivity Threshold:")
        self.lbl_thresh.pack(side=tk.LEFT)
        self.img_thresh_var = tk.IntVar(value=10)
        tk.Scale(
            sub_ctrl, from_=0, to=100, orient=tk.HORIZONTAL, variable=self.img_thresh_var,
            showvalue=True, length=120, command=lambda _: self._render_image_views()
        ).pack(side=tk.LEFT, padx=(4, 12))

        self.lbl_blend = tk.Label(sub_ctrl, text="Onion-Skin Blend (L <-> R):")
        self.lbl_blend.pack(side=tk.LEFT)
        self.img_blend_var = tk.IntVar(value=50)
        tk.Scale(
            sub_ctrl, from_=0, to=100, orient=tk.HORIZONTAL, variable=self.img_blend_var,
            showvalue=True, length=120, command=lambda _: self._render_image_views()
        ).pack(side=tk.LEFT, padx=(4, 12))

        self.red_overlay_var = tk.BooleanVar(value=True)
        self.chk_overlay = tk.Checkbutton(
            sub_ctrl, text="Red Highlight Overlay", variable=self.red_overlay_var, command=self._render_image_views
        )
        self.chk_overlay.pack(side=tk.LEFT, padx=6)

        self.lbl_zoom = tk.Label(sub_ctrl, text="Zoom: 100%")
        self.lbl_zoom.pack(side=tk.LEFT, padx=(12, 4))
        ttk.Button(sub_ctrl, text="+", width=3, command=lambda: self._adjust_img_zoom(0.25)).pack(side=tk.LEFT, padx=1)
        ttk.Button(sub_ctrl, text="-", width=3, command=lambda: self._adjust_img_zoom(-0.25)).pack(side=tk.LEFT, padx=1)
        ttk.Button(sub_ctrl, text="Reset", command=lambda: self._adjust_img_zoom(0.0, reset=True)).pack(side=tk.LEFT, padx=3)

        grid = ttk.Frame(self.image_tab, padding=8)
        grid.pack(fill=tk.BOTH, expand=True)

        self.lbl_img1 = tk.Label(grid, text="Left Image", relief=tk.GROOVE)
        self.lbl_img2 = tk.Label(grid, text="Onion-Skin Blend (Left / Right)", relief=tk.GROOVE)
        self.lbl_diff = tk.Label(grid, text="Visual Diff Highlight", relief=tk.GROOVE)

        self.lbl_img1.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=4)
        self.lbl_img2.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=4)
        self.lbl_diff.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=4)

        for lbl in (self.lbl_img1, self.lbl_img2, self.lbl_diff):
            lbl.bind("<MouseWheel>", self._on_img_wheel)

    def _pick_img(self, target_var: tk.StringVar):
        path = filedialog.askopenfilename(
            title="Select Image", filetypes=[("Images", "*.png *.jpg *.jpeg *.bmp *.webp *.gif *.tiff")]
        )
        if path:
            target_var.set(path)
            if self.left_img_var.get() and self.right_img_var.get():
                self.run_image_diff()

    def _adjust_img_zoom(self, delta: float, reset: bool = False):
        if reset:
            self.img_zoom = 1.0
        else:
            self.img_zoom = min(max(self.img_zoom + delta, 0.25), 4.0)
        self.lbl_zoom.configure(text=f"Zoom: {int(self.img_zoom * 100)}%")
        self._render_image_views()

    def _on_img_wheel(self, event):
        delta = 0.15 if getattr(event, "delta", 0) > 0 else -0.15
        self._adjust_img_zoom(delta)

    def run_image_diff(self):
        p1, p2 = self.left_img_var.get().strip(), self.right_img_var.get().strip()
        if not p1 or not p2:
            messagebox.showwarning("Missing Images", "Select both Left and Right images first.")
            return

        self._save_history_entry("img", p1, p2)
        im1 = Image.open(p1).convert("RGB")
        im2 = Image.open(p2).convert("RGB")

        max_w = max(im1.width, im2.width)
        max_h = max(im1.height, im2.height)
        if im1.size != (max_w, max_h):
            im1 = ImageOps.pad(im1, (max_w, max_h), color=(30, 30, 30))
        if im2.size != (max_w, max_h):
            im2 = ImageOps.pad(im2, (max_w, max_h), color=(30, 30, 30))

        self.raw_im1 = im1
        self.raw_im2 = im2
        self._render_image_views()

    def _render_image_views(self):
        if self.raw_im1 is None or self.raw_im2 is None:
            return

        im1, im2 = self.raw_im1, self.raw_im2
        thresh = self.img_thresh_var.get()
        alpha = self.img_blend_var.get() / 100.0

        diff = ImageChops.difference(im1, im2)
        gray_diff = diff.convert("L")
        mask = gray_diff.point(lambda p: 255 if p > thresh else 0)

        diff_pixels = int(ImageStat.Stat(mask).sum[0] // 255)
        total_pixels = im1.width * im1.height
        pct = (diff_pixels / total_pixels) * 100 if total_pixels else 0.0

        # Middle pane: Onion-skin transparency blend between Left and Right
        onion_img = Image.blend(im1, im2, alpha)

        # Right pane: Red Highlight Overlay on dimmed grayscale base OR raw binary mask
        if self.red_overlay_var.get():
            faded_base = ImageOps.grayscale(im1).convert("RGB")
            faded_base = Image.blend(faded_base, Image.new("RGB", im1.size, (20, 20, 20)), 0.45)
            red_layer = Image.new("RGB", im1.size, (255, 45, 45))
            diff_vis = Image.composite(red_layer, faded_base, mask)
        else:
            diff_vis = mask.convert("RGB")

        base_w = max(360, (self.winfo_width() - 90) // 3)
        base_h = max(360, self.winfo_height() - 230)
        box = (int(base_w * self.img_zoom), int(base_h * self.img_zoom))

        self._tk_im1 = ImageTk.PhotoImage(ImageOps.contain(im1, box))
        self._tk_im2 = ImageTk.PhotoImage(ImageOps.contain(onion_img, box))
        self._tk_diff = ImageTk.PhotoImage(ImageOps.contain(diff_vis, box))

        self.lbl_img1.configure(image=self._tk_im1, text="")
        self.lbl_img2.configure(image=self._tk_im2, text="")
        self.lbl_diff.configure(image=self._tk_diff, text="")
        self.img_status_lbl.configure(
            text=f"Resolution: {im1.width}x{im1.height} | Thresh: {thresh} | Changed Pixels: {diff_pixels:,} ({pct:.2f}%)"
        )

    # =========================================================================
    # DRAG-AND-DROP & SINGLE-INSTANCE IPC
    # =========================================================================
    def _bind_drag_and_drop(self):
        self._win_drop_handler = WindowsDropHandler(self, self._on_windows_drop)

    def _on_windows_drop(self, paths: list[str], x_root: int, y_root: int):
        target_side = "left" if x_root < (self.winfo_rootx() + self.winfo_width() // 2) else "right"
        self.handle_incoming_paths(paths, preferred_side=target_side)

    def _start_ipc_listener(self):
        def server_loop():
            try:
                srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                srv.bind(("127.0.0.1", IPC_PORT))
                srv.listen(5)
            except OSError:
                return
            while True:
                try:
                    conn, _ = srv.accept()
                    with conn:
                        data = conn.recv(65536).decode("utf-8", errors="ignore")
                        paths = [line.strip() for line in data.splitlines() if line.strip()]
                        if paths:
                            self.after(0, lambda p=paths: self._enqueue_cli_paths(p))
                except OSError:
                    break

        threading.Thread(target=server_loop, daemon=True).start()

    def _enqueue_cli_paths(self, paths: list[str]):
        self._pending_cli_paths.extend(paths)
        if self._cli_batch_timer is not None:
            self.after_cancel(self._cli_batch_timer)
        self._cli_batch_timer = self.after(200, self._flush_cli_paths)

    def _flush_cli_paths(self):
        self._cli_batch_timer = None
        batch = self._pending_cli_paths[:]
        self._pending_cli_paths.clear()
        self.handle_incoming_paths(batch)
        self.deiconify()
        self.lift()
        self.focus_force()

    def handle_incoming_paths(self, paths: list[str], preferred_side: str = "left"):
        valid = [str(Path(p).resolve()) for p in paths if Path(p).exists()]
        if not valid:
            return

        if len(valid) >= 2:
            p1, p2 = Path(valid[0]), Path(valid[1])
            if p1.is_dir() and p2.is_dir():
                self.left_dir_var.set(str(p1))
                self.right_dir_var.set(str(p2))
                self.notebook.select(self.folder_tab)
                self.run_folder_diff()
            elif p1.suffix.lower() in IMAGE_EXTS and p2.suffix.lower() in IMAGE_EXTS:
                self.left_img_var.set(str(p1))
                self.right_img_var.set(str(p2))
                self.notebook.select(self.image_tab)
                self.run_image_diff()
            else:
                self.left_file_var.set(str(p1))
                self.right_file_var.set(str(p2))
                self.notebook.select(self.file_tab)
                self.run_file_diff()
            return

        single = Path(valid[0])
        if single.is_dir():
            self.notebook.select(self.folder_tab)
            if preferred_side == "right" or (self.left_dir_var.get() and not self.right_dir_var.get()):
                self.right_dir_var.set(str(single))
            else:
                self.left_dir_var.set(str(single))
            if self.left_dir_var.get() and self.right_dir_var.get():
                self.run_folder_diff()
        elif single.suffix.lower() in IMAGE_EXTS:
            self.notebook.select(self.image_tab)
            if preferred_side == "right" or (self.left_img_var.get() and not self.right_img_var.get()):
                self.right_img_var.set(str(single))
            else:
                self.left_img_var.set(str(single))
            if self.left_img_var.get() and self.right_img_var.get():
                self.run_image_diff()
        else:
            self.notebook.select(self.file_tab)
            if preferred_side == "right" or (self.left_file_var.get() and not self.right_file_var.get()):
                self.right_file_var.set(str(single))
            else:
                self.left_file_var.set(str(single))
            if self.left_file_var.get() and self.right_file_var.get():
                self.run_file_diff()


def main():
    cli_paths = [arg for arg in sys.argv[1:] if Path(arg).exists()]
    if cli_paths and try_forward_to_existing_instance(cli_paths):
        sys.exit(0)

    app = DiffProApp(initial_paths=cli_paths)
    app.mainloop()


if __name__ == "__main__":
    main()
