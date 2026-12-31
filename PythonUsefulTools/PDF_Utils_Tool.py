import ctypes
from ctypes import wintypes
import io
import os
import re
import threading
import tkinter as tk
from tkinter import ttk, filedialog
from pathlib import Path
from typing import List
import cv2
import numpy as np
import pandas as pd
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from tkinter import ttk, filedialog, messagebox

try:
    import pytesseract
    OCR_AVAILABLE = True
except ImportError:
    OCR_AVAILABLE = False

WIN32_DND_AVAILABLE = os.name == "nt"


def parse_page_ranges(range_str: str, max_pages: int) -> List[int]:
    indices = set()
    for part in range_str.split(","):
        part = part.strip()
        if "-" in part:
            start_s, end_s = part.split("-", 1)
            if start_s.strip().isdigit() and end_s.strip().isdigit():
                start = max(1, int(start_s))
                end = min(max_pages, int(end_s))
                for p in range(start, end + 1):
                    indices.add(p - 1)
        elif part.isdigit():
            p = int(part)
            if 1 <= p <= max_pages:
                indices.add(p - 1)
    return sorted(indices)


def _get_font(size: int):
    for font_name in ["arial.ttf", "segoeui.ttf", "calibri.ttf", "DejaVuSans.ttf"]:
        try:
            return ImageFont.truetype(font_name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def create_watermark_pdf_page(text: str, width_pt: float, height_pt: float):
    """Create a 1-page transparent vector PDF overlay with a diagonal watermark."""
    safe_text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    cx = width_pt / 2.0
    cy = height_pt / 2.0
    font_size = max(28, int(min(width_pt, height_pt) / 11))
    # 35-degree rotation matrix: cos(35)=0.819, sin(35)=0.574
    stream = (
        f"q\n"
        f"0.82 0.18 0.18 rg\n"
        f"BT\n"
        f"/F1 {font_size} Tf\n"
        f"0.819 0.574 -0.574 0.819 {cx - (len(text) * font_size * 0.22):.1f} {cy - (len(text) * font_size * 0.12):.1f} Tm\n"
        f"({safe_text}) Tj\n"
        f"ET\n"
        f"Q\n"
    ).encode("latin-1", errors="replace")

    writer = PdfWriter()
    page = writer.add_blank_page(width=width_pt, height=height_pt)
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    font_dict = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica-Bold"),
    })
    resources = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font_dict)})
    })
    page[NameObject("/Resources")] = resources
    content_obj = DecodedStreamObject()
    content_obj.set_data(stream)
    page[NameObject("/Contents")] = writer._add_object(content_obj)
    return page


def create_page_number_overlay(label: str, width_pt: float, height_pt: float, position: str = "Bottom Center"):
    """Create a 1-page transparent vector PDF overlay with a page number stamp."""
    safe_text = label.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    font_size = 11
    margin = 28.0
    est_width = len(label) * (font_size * 0.52)

    if "Left" in position:
        x = margin
    elif "Right" in position:
        x = max(margin, width_pt - est_width - margin)
    else:
        x = max(margin, (width_pt - est_width) / 2.0)

    y = (height_pt - margin) if "Top" in position else margin

    stream = (
        f"q\n"
        f"0.25 0.25 0.25 rg\n"
        f"BT\n"
        f"/F1 {font_size} Tf\n"
        f"1 0 0 1 {x:.1f} {y:.1f} Tm\n"
        f"({safe_text}) Tj\n"
        f"ET\n"
        f"Q\n"
    ).encode("latin-1", errors="replace")

    writer = PdfWriter()
    page = writer.add_blank_page(width=width_pt, height=height_pt)
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    font_dict = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    resources = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font_dict)})
    })
    page[NameObject("/Resources")] = resources
    content_obj = DecodedStreamObject()
    content_obj.set_data(stream)
    page[NameObject("/Contents")] = writer._add_object(content_obj)
    return page


class DarkPDFStudio(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Offline PDF Studio — Complete All-In-One Desktop PDF Suite")
        self.geometry("1480x900")
        
        # Open maximized (Windows / macOS) with a fallback for Linux
        try:
            self.state("zoomed")
        except tk.TclError:
            self.attributes("-zoomed", True)
            
        self.minsize(920, 680)

        self.bg_dark = "#181825"
        self.bg_panel = "#1E1E2E"
        self.bg_input = "#2A2A3C"
        self.fg_text = "#CDD6F4"
        self.fg_muted = "#A6ADC8"
        self.accent = "#89B4FA"
        self.accent_hover = "#74C7EC"
        self.success = "#A6E3A1"
        self.danger = "#F38BA8"

        self.configure(bg=self.bg_dark)
        self._setup_styles()
        self._build_ui()

        self._old_wndproc = None
        self._wndproc_ref = None
        if WIN32_DND_AVAILABLE:
            self.after(200, self._enable_windows_drag_and_drop)

    def show_error(self, title: str, message: str):
        self.log(f"ERROR [{title}]: {message}")
        self.after(0, lambda: messagebox.showerror(title, message))

    def show_warning(self, title: str, message: str):
        self.log(f"WARNING [{title}]: {message}")
        self.after(0, lambda: messagebox.showwarning(title, message))

    def show_info(self, title: str, message: str):
        self.log(f"INFO [{title}]: {message}")
        self.after(0, lambda: messagebox.showinfo(title, message))

    def _enable_windows_drag_and_drop(self):
        """64-bit safe native Windows Drag-and-Drop using ctypes SetWindowLongPtrW."""
        try:
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()

            GWL_WNDPROC = -4
            WM_DROPFILES = 0x0233

            LRESULT = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(
                LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
            )

            user32 = ctypes.windll.user32
            shell32 = ctypes.windll.shell32

            user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, WNDPROC]
            user32.SetWindowLongPtrW.restype = ctypes.c_void_p

            user32.CallWindowProcW.argtypes = [
                ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
            ]
            user32.CallWindowProcW.restype = LRESULT

            shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
            shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
            shell32.DragQueryFileW.restype = wintypes.UINT
            shell32.DragFinish.argtypes = [wintypes.HANDLE]

            def py_wndproc(h, msg, wparam, lparam):
                if msg == WM_DROPFILES:
                    hdrop = wintypes.HANDLE(wparam)
                    count = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
                    dropped_files = []
                    for i in range(count):
                        length = shell32.DragQueryFileW(hdrop, i, None, 0) + 1
                        buf = ctypes.create_unicode_buffer(length)
                        shell32.DragQueryFileW(hdrop, i, buf, length)
                        dropped_files.append(buf.value)
                    shell32.DragFinish(hdrop)
                    self.after(10, lambda files=dropped_files: self._handle_dropped_files(files))
                    return 0
                return user32.CallWindowProcW(self._old_wndproc, h, msg, wparam, lparam)

            # Keep strong reference on self so garbage collector never frees the C callback
            self._wndproc_ref = WNDPROC(py_wndproc)
            shell32.DragAcceptFiles(hwnd, True)
            self._old_wndproc = user32.SetWindowLongPtrW(hwnd, GWL_WNDPROC, self._wndproc_ref)
            self.log("64-bit Windows Drag-and-Drop ready! Drop PDFs, images, or folders anywhere on the window.")
        except Exception as e:
            self.log(f"Drag-and-Drop unavailable ({e}); use '+ Add Files' or 'Browse'.")

    def _handle_dropped_files(self, file_paths: List[str]):
        if not file_paths:
            return

        current_tab = self.notebook.select()
        first_path = Path(file_paths[0])

        if current_tab == str(self.tab_merge):
            valid_exts = {".pdf", ".jpg", ".jpeg", ".png", ".bmp"}
            added = 0
            for raw_path in file_paths:
                p = Path(raw_path)
                if p.is_dir():
                    for child in sorted(p.iterdir()):
                        if child.suffix.lower() in valid_exts:
                            self.merge_listbox.insert("end", str(child))
                            added += 1
                elif p.exists() and p.suffix.lower() in valid_exts:
                    self.merge_listbox.insert("end", str(p))
                    added += 1
            self.log(f"[Merge Tab] Added {added} file(s) to merge queue.")

        elif current_tab == str(self.tab_split):
            if first_path.suffix.lower() == ".pdf":
                self.split_file_var.set(str(first_path))
                pages = len(PdfReader(str(first_path)).pages)
                self.log(f"[Edit/Stamp Tab] Loaded '{first_path.name}' ({pages} pages).")
            else:
                self.log("[Edit/Stamp Tab] Please drop a .pdf file.")

        elif current_tab == str(self.tab_images):
            if first_path.suffix.lower() == ".pdf":
                self.img_pdf_var.set(str(first_path))
                pages = len(PdfReader(str(first_path)).pages)
                self.log(f"[Export/Render Tab] Loaded '{first_path.name}' ({pages} pages).")
            else:
                self.log("[Export/Render Tab] Please drop a .pdf file.")

        elif current_tab == str(self.tab_security):
            if first_path.suffix.lower() == ".pdf":
                self.sec_file_var.set(str(first_path))
                self.log(f"[Security Tab] Loaded '{first_path.name}'.")
            else:
                self.log("[Security Tab] Please drop a .pdf file.")

        elif current_tab == str(self.tab_ocr):
            if first_path.suffix.lower() == ".pdf":
                self.ocr_file_var.set(str(first_path))
                self.log(f"[OCR Tab] Loaded '{first_path.name}'.")
            else:
                self.log("[OCR Tab] Please drop a .pdf file.")

        elif current_tab == str(self.tab_search):
            target_dir = first_path if first_path.is_dir() else first_path.parent
            self.search_dir_var.set(str(target_dir))
            self.log(f"[Search Tab] Set search folder to '{target_dir}'.")

    def _setup_styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")

        style.configure(".", background=self.bg_dark, foreground=self.fg_text, font=("Segoe UI", 10))
        style.configure("TFrame", background=self.bg_dark)
        style.configure("Card.TFrame", background=self.bg_panel)
        style.configure("TLabel", background=self.bg_dark, foreground=self.fg_text)
        style.configure("Card.TLabel", background=self.bg_panel, foreground=self.fg_text)
        style.configure("CardBold.TLabel", background=self.bg_panel, foreground=self.accent, font=("Segoe UI", 10, "bold"))
        style.configure("Header.TLabel", font=("Segoe UI", 14, "bold"), foreground=self.accent)
        style.configure("Sub.TLabel", font=("Segoe UI", 9), foreground=self.fg_muted)

        style.configure("TNotebook", background=self.bg_dark, borderwidth=0)
        style.configure(
            "TNotebook.Tab",
            background=self.bg_panel,
            foreground=self.fg_muted,
            padding=[11, 8],
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", self.bg_input)],
            foreground=[("selected", self.accent)],
        )

        style.configure(
            "Accent.TButton",
            background=self.accent,
            foreground="#11111B",
            font=("Segoe UI", 9, "bold"),
            padding=[12, 6],
            borderwidth=0,
        )
        style.map("Accent.TButton", background=[("active", self.accent_hover)])

        style.configure(
            "Secondary.TButton",
            background=self.bg_input,
            foreground=self.fg_text,
            padding=[10, 5],
            borderwidth=0,
        )
        style.map("Secondary.TButton", background=[("active", "#36364F")])

        style.configure("TEntry", fieldbackground=self.bg_input, foreground=self.fg_text, insertcolor=self.fg_text)
        style.configure("TCombobox", fieldbackground=self.bg_input, background=self.bg_input, foreground=self.fg_text)
        style.configure("TCheckbutton", background=self.bg_dark, foreground=self.fg_text)

        style.configure(
            "Treeview",
            background=self.bg_panel,
            foreground=self.fg_text,
            fieldbackground=self.bg_panel,
            rowheight=26,
            borderwidth=0,
        )
        style.configure(
            "Treeview.Heading",
            background=self.bg_input,
            foreground=self.accent,
            font=("Segoe UI", 9, "bold"),
        )

    def _build_ui(self):
        header_frame = ttk.Frame(self, padding=(16, 12, 16, 6))
        header_frame.pack(fill="x")
        ttk.Label(header_frame, text="Offline PDF Studio", style="Header.TLabel").pack(side="left")
        ttk.Label(
            header_frame,
            text="100% Local • Merge • Split • Rotate • Watermark • Page Numbers • Render Images • Encrypt • OCR • Search",
            style="Sub.TLabel",
        ).pack(side="right", pady=4)

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=16, pady=6)

        self.tab_merge = ttk.Frame(self.notebook, padding=14)
        self.tab_split = ttk.Frame(self.notebook, padding=14)
        self.tab_images = ttk.Frame(self.notebook, padding=14)
        self.tab_security = ttk.Frame(self.notebook, padding=14)
        self.tab_ocr = ttk.Frame(self.notebook, padding=14)
        self.tab_search = ttk.Frame(self.notebook, padding=14)

        self.notebook.add(self.tab_merge, text="1. Merge & Img -> PDF")
        self.notebook.add(self.tab_split, text="2. Split, Stamp & Edit")
        self.notebook.add(self.tab_images, text="3. PDF -> PNG/JPG")
        self.notebook.add(self.tab_security, text="4. Protect & Metadata")
        self.notebook.add(self.tab_ocr, text="5. Extract Text / OCR")
        self.notebook.add(self.tab_search, text="6. Batch Folder Search")

        self._build_merge_tab()
        self._build_split_tab()
        self._build_images_tab()
        self._build_security_tab()
        self._build_ocr_tab()
        self._build_search_tab()

        log_frame = ttk.Frame(self, padding=(16, 4, 16, 12))
        log_frame.pack(fill="x")
        ttk.Label(log_frame, text="Activity Log:", style="Sub.TLabel").pack(anchor="w")
        self.log_box = tk.Text(
            log_frame,
            height=5,
            bg=self.bg_panel,
            fg=self.success,
            font=("Consolas", 9),
            relief="flat",
            state="disabled",
        )
        self.log_box.pack(fill="x", pady=(4, 0))
        self.log("Ready. Drag & drop files onto any active tab or use Browse buttons.")

    def log(self, message: str):
        def _append():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", "> " + str(message) + chr(10))
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        self.after(0, _append)

    def run_in_thread(self, target_fn):
        threading.Thread(target=target_fn, daemon=True).start()

    # =========================================================================
    # TAB 1: MERGE PDFs & IMAGES TO PDF
    # =========================================================================
    def _build_merge_tab(self):
        ttk.Label(
            self.tab_merge,
            text="Drop PDFs, Images (.jpg, .png), or folders here to combine them into a single PDF:",
        ).pack(anchor="w", pady=(0, 8))

        list_frame = ttk.Frame(self.tab_merge)
        list_frame.pack(fill="both", expand=True)

        self.merge_listbox = tk.Listbox(
            list_frame,
            bg=self.bg_panel,
            fg=self.fg_text,
            selectbackground=self.accent,
            selectforeground="#11111B",
            font=("Segoe UI", 10),
            relief="flat",
            activestyle="none",
        )
        self.merge_listbox.pack(side="left", fill="both", expand=True)

        btn_col = ttk.Frame(list_frame, padding=(10, 0, 0, 0))
        btn_col.pack(side="right", fill="y")

        ttk.Button(btn_col, text="+ Add Files", style="Secondary.TButton", command=self._merge_add_files).pack(fill="x", pady=3)
        ttk.Button(btn_col, text="Move Up", style="Secondary.TButton", command=lambda: self._move_item(-1)).pack(fill="x", pady=3)
        ttk.Button(btn_col, text="Move Down", style="Secondary.TButton", command=lambda: self._move_item(1)).pack(fill="x", pady=3)
        ttk.Button(btn_col, text="Reverse Order", style="Secondary.TButton", command=self._merge_reverse).pack(fill="x", pady=3)
        ttk.Button(btn_col, text="Remove Selected", style="Secondary.TButton", command=self._merge_remove).pack(fill="x", pady=3)
        ttk.Button(btn_col, text="Clear All", style="Secondary.TButton", command=lambda: self.merge_listbox.delete(0, "end")).pack(fill="x", pady=3)

        action_bar = ttk.Frame(self.tab_merge, padding=(0, 12, 0, 0))
        action_bar.pack(fill="x")
        ttk.Button(
            action_bar,
            text="Combine & Save as PDF",
            style="Accent.TButton",
            command=lambda: self.run_in_thread(self._execute_merge),
        ).pack(side="right")

    def _merge_add_files(self):
        files = filedialog.askopenfilenames(
            title="Select PDFs or Images",
            filetypes=[("PDF & Images", "*.pdf *.jpg *.jpeg *.png *.bmp"), ("All Files", "*.*")],
        )
        for f in files:
            self.merge_listbox.insert("end", f)
        if files:
            self.log(f"Added {len(files)} file(s) to merge queue.")

    def _move_item(self, direction: int):
        sel = self.merge_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        new_idx = idx + direction
        if 0 <= new_idx < self.merge_listbox.size():
            item = self.merge_listbox.get(idx)
            self.merge_listbox.delete(idx)
            self.merge_listbox.insert(new_idx, item)
            self.merge_listbox.selection_set(new_idx)

    def _merge_reverse(self):
        items = list(self.merge_listbox.get(0, "end"))
        self.merge_listbox.delete(0, "end")
        for item in reversed(items):
            self.merge_listbox.insert("end", item)
        self.log("Reversed merge queue order.")

    def _merge_remove(self):
        for idx in reversed(self.merge_listbox.curselection()):
            self.merge_listbox.delete(idx)

    def _execute_merge(self):
        items = list(self.merge_listbox.get(0, "end"))
        if not items:
            self.log("Merge queue is empty.")
            self.show_warning("Missing File", "Please select or drop a PDF file first.")
            return
        out_path = filedialog.asksaveasfilename(
            defaultextension=".pdf", filetypes=[("PDF File", "*.pdf")], initialfile="merged_output.pdf"
        )
        if not out_path:
            return

        self.log(f"Merging {len(items)} files...")
        writer = PdfWriter()
        temp_pdfs = []
        try:
            for item_str in items:
                p = Path(item_str)
                if p.suffix.lower() == ".pdf":
                    writer.append(str(p))
                else:
                    img = Image.open(p)
                    if img.mode in ("RGBA", "P"):
                        img = img.convert("RGB")
                    tmp = p.with_suffix(".tmp_conv.pdf")
                    img.save(tmp)
                    temp_pdfs.append(tmp)
                    writer.append(str(tmp))

            with open(out_path, "wb") as f:
                writer.write(f)
            self.log(f"SUCCESS: Created {out_path}")
        except Exception as e:
            self.log(f"ERROR merging files: {e}")
        finally:
            for t in temp_pdfs:
                if t.exists():
                    t.unlink()

    # =========================================================================
    # TAB 2: SPLIT, ROTATE, WATERMARK, PAGE NUMBERS & COMPRESS
    # =========================================================================
    def _build_split_tab(self):
        self.split_file_var = tk.StringVar()
        self.page_range_var = tk.StringVar(value="1-3, 5")
        self.rotate_angle_var = tk.StringVar(value="90° Clockwise")
        self.rotate_pages_var = tk.StringVar(value="all")
        self.watermark_text_var = tk.StringVar(value="CONFIDENTIAL")
        self.pagenum_pos_var = tk.StringVar(value="Bottom Center")
        self.pagenum_fmt_var = tk.StringVar(value="Page {n} of {total}")

        row1 = ttk.Frame(self.tab_split)
        row1.pack(fill="x", pady=(0, 6))
        ttk.Label(row1, text="Source PDF (or drop here):").pack(side="left")
        ttk.Entry(row1, textvariable=self.split_file_var, width=55).pack(side="left", padx=8, fill="x", expand=True)
        ttk.Button(row1, text="Browse...", style="Secondary.TButton", command=self._browse_split_pdf).pack(side="right")

        split_card = ttk.Frame(self.tab_split, style="Card.TFrame", padding=9)
        split_card.pack(fill="x", pady=4)
        ttk.Label(split_card, text="1. Extract, Delete, or Burst Pages (e.g. 1-3, 5, 8-10):", style="CardBold.TLabel").pack(anchor="w")
        r_row = ttk.Frame(split_card, style="Card.TFrame", padding=(0, 5, 0, 0))
        r_row.pack(fill="x")
        ttk.Entry(r_row, textvariable=self.page_range_var, width=20).pack(side="left")
        ttk.Button(
            r_row,
            text="Extract Range",
            style="Accent.TButton",
            command=lambda: self.run_in_thread(self._execute_extract_range),
        ).pack(side="left", padx=6)
        ttk.Button(
            r_row,
            text="Delete Range",
            style="Secondary.TButton",
            command=lambda: self.run_in_thread(self._execute_delete_range),
        ).pack(side="left", padx=4)
        ttk.Button(
            r_row,
            text="Burst All Pages",
            style="Secondary.TButton",
            command=lambda: self.run_in_thread(self._execute_burst),
        ).pack(side="left", padx=4)

        rot_card = ttk.Frame(self.tab_split, style="Card.TFrame", padding=9)
        rot_card.pack(fill="x", pady=4)
        ttk.Label(rot_card, text="2. Rotate Pages:", style="CardBold.TLabel").pack(anchor="w")
        rot_row = ttk.Frame(rot_card, style="Card.TFrame", padding=(0, 5, 0, 0))
        rot_row.pack(fill="x")
        ttk.Label(rot_row, text="Pages ('all' or '1-3,5'):", style="Card.TLabel").pack(side="left")
        ttk.Entry(rot_row, textvariable=self.rotate_pages_var, width=14).pack(side="left", padx=6)
        angle_combo = ttk.Combobox(
            rot_row,
            textvariable=self.rotate_angle_var,
            values=["90° Clockwise", "180° Flip", "270° (90° Counter-Clockwise)"],
            state="readonly",
            width=26,
        )
        angle_combo.pack(side="left", padx=6)
        ttk.Button(
            rot_row,
            text="Rotate & Save",
            style="Accent.TButton",
            command=lambda: self.run_in_thread(self._execute_rotate),
        ).pack(side="left", padx=6)

        wm_card = ttk.Frame(self.tab_split, style="Card.TFrame", padding=9)
        wm_card.pack(fill="x", pady=4)
        ttk.Label(wm_card, text="3. Diagonal Watermark & Page Number Stamps:", style="CardBold.TLabel").pack(anchor="w")
        wm_row = ttk.Frame(wm_card, style="Card.TFrame", padding=(0, 5, 0, 0))
        wm_row.pack(fill="x")
        ttk.Label(wm_row, text="Watermark:", style="Card.TLabel").pack(side="left")
        ttk.Entry(wm_row, textvariable=self.watermark_text_var, width=22).pack(side="left", padx=6)
        ttk.Button(
            wm_row,
            text="Stamp Watermark",
            style="Accent.TButton",
            command=lambda: self.run_in_thread(self._execute_watermark),
        ).pack(side="left", padx=(0, 14))

        ttk.Combobox(
            wm_row,
            textvariable=self.pagenum_pos_var,
            values=["Bottom Center", "Bottom Right", "Bottom Left", "Top Right", "Top Center"],
            state="readonly",
            width=15,
        ).pack(side="left", padx=4)
        ttk.Entry(wm_row, textvariable=self.pagenum_fmt_var, width=18).pack(side="left", padx=4)
        ttk.Button(
            wm_row,
            text="Stamp Page Numbers",
            style="Accent.TButton",
            command=lambda: self.run_in_thread(self._execute_page_numbers),
        ).pack(side="left", padx=4)

        comp_card = ttk.Frame(self.tab_split, style="Card.TFrame", padding=9)
        comp_card.pack(fill="x", pady=4)
        ttk.Label(comp_card, text="4. Optimize & Reorder:", style="CardBold.TLabel").pack(anchor="w")
        c_row = ttk.Frame(comp_card, style="Card.TFrame", padding=(0, 5, 0, 0))
        c_row.pack(fill="x")
        ttk.Button(
            c_row,
            text="Lossless Stream Compress",
            style="Accent.TButton",
            command=lambda: self.run_in_thread(self._execute_compress),
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            c_row,
            text="Reverse All Pages Order",
            style="Secondary.TButton",
            command=lambda: self.run_in_thread(self._execute_reverse_pdf),
        ).pack(side="left")

    def _browse_split_pdf(self):
        f = filedialog.askopenfilename(filetypes=[("PDF Files", "*.pdf")])
        if f:
            self.split_file_var.set(f)
            reader = PdfReader(f)
            self.log(f"Loaded '{Path(f).name}' ({len(reader.pages)} pages).")

    def _execute_extract_range(self):
        src = Path(self.split_file_var.get())
        if not src.exists():
            self.log("Please select or drop a valid PDF file first.")
            return
        out_path = filedialog.asksaveasfilename(defaultextension=".pdf", initialfile=f"{src.stem}_extracted.pdf")
        if not out_path:
            return

        reader = PdfReader(str(src))
        indices = parse_page_ranges(self.page_range_var.get(), len(reader.pages))
        if not indices:
            self.log("Invalid page range specified.")
            return

        writer = PdfWriter()
        for i in indices:
            writer.add_page(reader.pages[i])
        with open(out_path, "wb") as f:
            writer.write(f)
        self.log(f"Extracted {len(indices)} page(s) -> {out_path}")

    def _execute_delete_range(self):
        src = Path(self.split_file_var.get())
        if not src.exists():
            self.log("Please select or drop a valid PDF file first.")
            return
        out_path = filedialog.asksaveasfilename(defaultextension=".pdf", initialfile=f"{src.stem}_trimmed.pdf")
        if not out_path:
            return

        reader = PdfReader(str(src))
        total = len(reader.pages)
        to_delete = set(parse_page_ranges(self.page_range_var.get(), total))
        if not to_delete:
            self.log("Invalid page range specified.")
            return

        writer = PdfWriter()
        kept = 0
        for i in range(total):
            if i not in to_delete:
                writer.add_page(reader.pages[i])
                kept += 1
        with open(out_path, "wb") as f:
            writer.write(f)
        self.log(f"Deleted {len(to_delete)} page(s), kept {kept} -> {out_path}")

    def _execute_burst(self):
        src = Path(self.split_file_var.get())
        if not src.exists():
            self.log("Please select or drop a valid PDF file first.")
            return
        out_dir = filedialog.askdirectory(title="Select Output Folder for Split Pages")
        if not out_dir:
            return

        reader = PdfReader(str(src))
        for idx, page in enumerate(reader.pages, start=1):
            writer = PdfWriter()
            writer.add_page(page)
            out_file = Path(out_dir) / f"{src.stem}_page_{idx:03d}.pdf"
            with open(out_file, "wb") as f:
                writer.write(f)
        self.log(f"Split {len(reader.pages)} pages into {out_dir}")

    def _execute_rotate(self):
        src = Path(self.split_file_var.get())
        if not src.exists():
            self.log("Please select or drop a valid PDF file first.")
            return

        angle_map = {
            "90° Clockwise": 90,
            "180° Flip": 180,
            "270° (90° Counter-Clockwise)": 270,
        }
        degrees = angle_map.get(self.rotate_angle_var.get(), 90)
        out_path = filedialog.asksaveasfilename(defaultextension=".pdf", initialfile=f"{src.stem}_rotated.pdf")
        if not out_path:
            return

        reader = PdfReader(str(src))
        total = len(reader.pages)
        target_spec = self.rotate_pages_var.get().strip().lower()
        target_indices = set(range(total)) if target_spec == "all" else set(parse_page_ranges(target_spec, total))

        writer = PdfWriter()
        for idx, page in enumerate(reader.pages):
            if idx in target_indices:
                page.rotate(degrees)
            writer.add_page(page)

        with open(out_path, "wb") as f:
            writer.write(f)
        self.log(f"Rotated {len(target_indices)} page(s) by {degrees}° -> {out_path}")

    def _execute_watermark(self):
        src = Path(self.split_file_var.get())
        wm_text = self.watermark_text_var.get().strip()
        if not src.exists() or not wm_text:
            self.log("Select a PDF and enter watermark text first.")
            return

        out_path = filedialog.asksaveasfilename(defaultextension=".pdf", initialfile=f"{src.stem}_watermarked.pdf")
        if not out_path:
            return

        self.log(f"Applying watermark '{wm_text}' to {src.name}...")
        reader = PdfReader(str(src))
        writer = PdfWriter()

        for page in reader.pages:
            w = float(page.mediabox.width)
            h = float(page.mediabox.height)
            wm_page = create_watermark_pdf_page(wm_text, w, h)
            page.merge_page(wm_page)
            writer.add_page(page)

        with open(out_path, "wb") as f:
            writer.write(f)
        self.log(f"Watermarked PDF saved -> {out_path}")

    def _execute_page_numbers(self):
        src = Path(self.split_file_var.get())
        fmt = self.pagenum_fmt_var.get().strip() or "Page {n} of {total}"
        pos = self.pagenum_pos_var.get()
        if not src.exists():
            self.log("Select or drop a PDF file first.")
            return

        out_path = filedialog.asksaveasfilename(defaultextension=".pdf", initialfile=f"{src.stem}_numbered.pdf")
        if not out_path:
            return

        self.log(f"Stamping page numbers ({pos})...")
        reader = PdfReader(str(src))
        total = len(reader.pages)
        writer = PdfWriter()

        for idx, page in enumerate(reader.pages, start=1):
            label = fmt.replace("{n}", str(idx)).replace("{total}", str(total))
            w = float(page.mediabox.width)
            h = float(page.mediabox.height)
            num_overlay = create_page_number_overlay(label, w, h, pos)
            page.merge_page(num_overlay)
            writer.add_page(page)

        with open(out_path, "wb") as f:
            writer.write(f)
        self.log(f"Stamped {total} pages with page numbers -> {out_path}")

    def _execute_compress(self):
        src = Path(self.split_file_var.get())
        if not src.exists():
            self.log("Please select or drop a valid PDF file first.")
            return
        out_path = filedialog.asksaveasfilename(defaultextension=".pdf", initialfile=f"{src.stem}_compressed.pdf")
        if not out_path:
            return

        before_kb = src.stat().st_size / 1024
        reader = PdfReader(str(src))
        writer = PdfWriter()
        for page in reader.pages:
            page.compress_content_streams()
            writer.add_page(page)
        with open(out_path, "wb") as f:
            writer.write(f)

        after_kb = Path(out_path).stat().st_size / 1024
        saved = max(0.0, round((1 - (after_kb / before_kb)) * 100, 1)) if before_kb > 0 else 0.0
        self.log(f"Compressed: {before_kb:.1f} KB -> {after_kb:.1f} KB ({saved}% saved)")

    def _execute_reverse_pdf(self):
        src = Path(self.split_file_var.get())
        if not src.exists():
            self.log("Please select or drop a valid PDF file first.")
            return
        out_path = filedialog.asksaveasfilename(defaultextension=".pdf", initialfile=f"{src.stem}_reversed.pdf")
        if not out_path:
            return

        reader = PdfReader(str(src))
        writer = PdfWriter()
        for page in reversed(reader.pages):
            writer.add_page(page)
        with open(out_path, "wb") as f:
            writer.write(f)
        self.log(f"Reversed {len(reader.pages)} pages -> {out_path}")

    # =========================================================================
    # TAB 3: PDF TO PNG/JPG RENDERING & EMBEDDED IMAGE EXTRACTION
    # =========================================================================
    def _build_images_tab(self):
        self.img_pdf_var = tk.StringVar()
        self.img_fmt_var = tk.StringVar(value="PNG")
        self.img_dpi_var = tk.StringVar(value="150 DPI (Standard)")

        r1 = ttk.Frame(self.tab_images)
        r1.pack(fill="x", pady=6)
        ttk.Label(r1, text="Source PDF (or drop here):").pack(side="left")
        ttk.Entry(r1, textvariable=self.img_pdf_var, width=55).pack(side="left", padx=8, fill="x", expand=True)
        ttk.Button(
            r1,
            text="Browse...",
            style="Secondary.TButton",
            command=lambda: self.img_pdf_var.set(filedialog.askopenfilename(filetypes=[("PDF Files", "*.pdf")])),
        ).pack(side="right")

        render_card = ttk.Frame(self.tab_images, style="Card.TFrame", padding=12)
        render_card.pack(fill="x", pady=8)
        ttk.Label(render_card, text="1. Render Full PDF Pages as Images (PNG / JPG):", style="CardBold.TLabel").pack(anchor="w")
        ttk.Label(
            render_card,
            text="Converts every page of the PDF into high-resolution image files (uses Playwright offline renderer).",
            style="Card.TLabel",
        ).pack(anchor="w", pady=(2, 8))

        opt_row = ttk.Frame(render_card, style="Card.TFrame")
        opt_row.pack(fill="x")
        ttk.Label(opt_row, text="Format:", style="Card.TLabel").pack(side="left")
        ttk.Combobox(opt_row, textvariable=self.img_fmt_var, values=["PNG", "JPG"], state="readonly", width=10).pack(
            side="left", padx=8
        )
        ttk.Label(opt_row, text="Quality:", style="Card.TLabel").pack(side="left", padx=(8, 0))
        ttk.Combobox(
            opt_row,
            textvariable=self.img_dpi_var,
            values=["100 DPI (Fast)", "150 DPI (Standard)", "300 DPI (Print HD)"],
            state="readonly",
            width=22,
        ).pack(side="left", padx=8)
        ttk.Button(
            opt_row,
            text="Render All Pages to Folder",
            style="Accent.TButton",
            command=lambda: self.run_in_thread(self._execute_render_pages),
        ).pack(side="left", padx=10)

        ext_card = ttk.Frame(self.tab_images, style="Card.TFrame", padding=12)
        ext_card.pack(fill="x", pady=8)
        ttk.Label(ext_card, text="2. Extract Raw Embedded Photos / Scans Inside PDF:", style="CardBold.TLabel").pack(anchor="w")
        ttk.Label(
            ext_card,
            text="Pulls out original embedded images stored inside the PDF without re-compression.",
            style="Card.TLabel",
        ).pack(anchor="w", pady=(2, 8))
        ttk.Button(
            ext_card,
            text="Extract Embedded Images to Folder",
            style="Secondary.TButton",
            command=lambda: self.run_in_thread(self._execute_extract_embedded_images),
        ).pack(anchor="w")

    def _execute_render_pages(self):
        src = Path(self.img_pdf_var.get())
        if not src.exists():
            self.log("Select or drop a PDF file first.")
            return
        out_dir = filedialog.askdirectory(title="Select Folder to Save Rendered Page Images")
        if not out_dir:
            return

        fmt = self.img_fmt_var.get().lower()
        dpi_str = self.img_dpi_var.get()
        scale = 1.4 if "100" in dpi_str else (3.0 if "300" in dpi_str else 2.0)

        reader = PdfReader(str(src))
        total = len(reader.pages)
        self.log(f"Rendering {total} page(s) of '{src.name}' to {fmt.upper()}...")

        try:
            from playwright.sync_api import sync_playwright

            temp_dir = Path(out_dir) / "_tmp_render"
            temp_dir.mkdir(exist_ok=True)

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(device_scale_factor=scale)
                page_obj = context.new_page()

                for idx, pdf_page in enumerate(reader.pages, start=1):
                    w_px = int(float(pdf_page.mediabox.width) * 1.3333)
                    h_px = int(float(pdf_page.mediabox.height) * 1.3333)
                    page_obj.set_viewport_size({"width": max(400, w_px), "height": max(400, h_px)})

                    single_writer = PdfWriter()
                    single_writer.add_page(pdf_page)
                    tmp_pdf = temp_dir / f"p_{idx}.pdf"
                    with open(tmp_pdf, "wb") as f:
                        single_writer.write(f)

                    page_obj.goto(tmp_pdf.resolve().as_uri(), wait_until="networkidle")
                    page_obj.wait_for_timeout(250)

                    out_img = Path(out_dir) / f"{src.stem}_page_{idx:03d}.{fmt}"
                    if fmt == "jpg":
                        png_bytes = page_obj.screenshot(type="png")
                        im = Image.open(io.BytesIO(png_bytes)).convert("RGB")
                        im.save(out_img, format="JPEG", quality=92)
                    else:
                        page_obj.screenshot(path=str(out_img), type="png")

                    tmp_pdf.unlink(missing_ok=True)

                browser.close()
            if temp_dir.exists():
                temp_dir.rmdir()
            self.log(f"SUCCESS: Rendered {total} {fmt.upper()} image(s) -> {out_dir}")
        except Exception as e:
            self.log(f"Renderer notice ({e}). Falling back to embedded image extractor...")
            self._execute_extract_embedded_images(preset_dir=out_dir)

    def _execute_extract_embedded_images(self, preset_dir: str = ""):
        src = Path(self.img_pdf_var.get())
        if not src.exists():
            self.log("Select or drop a PDF file first.")
            return
        out_dir = preset_dir or filedialog.askdirectory(title="Select Folder for Extracted Images")
        if not out_dir:
            return

        reader = PdfReader(str(src))
        count = 0
        for p_idx, page in enumerate(reader.pages, start=1):
            for i_idx, img_file in enumerate(page.images, start=1):
                ext = Path(img_file.name).suffix or ".png"
                out_path = Path(out_dir) / f"{src.stem}_p{p_idx:03d}_img{i_idx}{ext}"
                out_path.write_bytes(img_file.data)
                count += 1
        self.log(f"Extracted {count} embedded image(s) -> {out_dir}")

    # =========================================================================
    # TAB 4: PROTECT, UNLOCK & METADATA INSPECTOR
    # =========================================================================
    def _build_security_tab(self):
        self.sec_file_var = tk.StringVar()
        self.sec_pass_var = tk.StringVar()

        r1 = ttk.Frame(self.tab_security)
        r1.pack(fill="x", pady=6)
        ttk.Label(r1, text="Target PDF (or drop here):").pack(side="left")
        ttk.Entry(r1, textvariable=self.sec_file_var, width=55).pack(side="left", padx=8, fill="x", expand=True)
        ttk.Button(
            r1,
            text="Browse...",
            style="Secondary.TButton",
            command=lambda: self.sec_file_var.set(filedialog.askopenfilename(filetypes=[("PDF Files", "*.pdf")])),
        ).pack(side="right")

        r2 = ttk.Frame(self.tab_security)
        r2.pack(fill="x", pady=10)
        ttk.Label(r2, text="Password:").pack(side="left")
        ttk.Entry(r2, textvariable=self.sec_pass_var, show="*", width=35).pack(side="left", padx=12)

        btn_row = ttk.Frame(self.tab_security, padding=(0, 6, 0, 10))
        btn_row.pack(fill="x")
        ttk.Button(
            btn_row,
            text="Encrypt PDF (Password)",
            style="Accent.TButton",
            command=self._execute_encrypt,
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            btn_row,
            text="Unlock / Remove Password",
            style="Secondary.TButton",
            command=self._execute_unlock,
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            btn_row,
            text="Strip All Metadata",
            style="Secondary.TButton",
            command=lambda: self.run_in_thread(self._execute_strip_meta_sec),
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            btn_row,
            text="Inspect Metadata",
            style="Secondary.TButton",
            command=self._inspect_pdf_metadata,
        ).pack(side="left")

        self.meta_box = tk.Text(self.tab_security, height=11, bg=self.bg_panel, fg=self.fg_text, font=("Consolas", 9), relief="flat")
        self.meta_box.pack(fill="both", expand=True, pady=(6, 0))

    def _inspect_pdf_metadata(self):
        src = Path(self.sec_file_var.get())
        if not src.exists():
            self.log("Select or drop a PDF file first.")
            return
        reader = PdfReader(str(src))
        lines = [
            f"File Name   : {src.name}",
            f"File Size   : {src.stat().st_size / 1024:.2f} KB",
            f"Total Pages : {len(reader.pages)}",
            f"Encrypted   : {'Yes' if reader.is_encrypted else 'No'}",
            "-" * 50,
        ]
        if not reader.is_encrypted and reader.metadata:
            for k, v in reader.metadata.items():
                lines.append(f"{k:<15}: {v}")
        self.meta_box.delete("1.0", "end")
        self.meta_box.insert("1.0", chr(10).join(lines))
        self.log(f"Inspected metadata for {src.name}")

    def _execute_strip_meta_sec(self):
        src = Path(self.sec_file_var.get())
        if not src.exists():
            self.log("Select or drop a PDF file first.")
            return
        out_path = filedialog.asksaveasfilename(defaultextension=".pdf", initialfile=f"{src.stem}_clean.pdf")
        if not out_path:
            return
        reader = PdfReader(str(src))
        writer = PdfWriter()
        for p in reader.pages:
            writer.add_page(p)
        writer.add_metadata({})
        with open(out_path, "wb") as f:
            writer.write(f)
        self.log(f"Stripped metadata -> {out_path}")

    def _execute_encrypt(self):
        src_str = self.sec_file_var.get().strip()
        pwd = self.sec_pass_var.get()
        if not src_str or not Path(src_str).exists():
            messagebox.showwarning("Missing File", "Select or drop a PDF file before encrypting.")
            self.show_warning("Missing File", "Please select or drop a PDF file first.")
            return
        if not pwd:
            messagebox.showwarning("Missing Password", "Enter a password in the Password box first.")
            return

        src = Path(src_str)
        out_path = filedialog.asksaveasfilename(
            defaultextension=".pdf",
            filetypes=[("PDF File", "*.pdf")],
            initialfile=f"{src.stem}_protected.pdf",
        )
        if not out_path:
            return

        def worker():
            try:
                reader = PdfReader(str(src))
                if reader.is_encrypted:
                    self.after(0, lambda: messagebox.showerror("Already Encrypted", "This PDF is already password-protected. Unlock it first."))
                    return

                writer = PdfWriter()
                for p in reader.pages:
                    writer.add_page(p)

                # Try AES-256 first; fall back to pure-Python RC4-128 if 'cryptography' is not installed
                try:
                    writer.encrypt(pwd, algorithm="AES-256")
                    algo = "AES-256"
                except Exception:
                    writer.encrypt(pwd, algorithm="RC4-128")
                    algo = "RC4-128"

                with open(out_path, "wb") as f:
                    writer.write(f)

                self.log(f"SUCCESS: Encrypted PDF ({algo}) saved -> {out_path}")
                self.after(0, lambda: messagebox.showinfo("Success", f"PDF encrypted using {algo} and saved to:\n{out_path}"))
            except Exception as e:
                self.log(f"ERROR encrypting PDF: {e}")
                self.after(0, lambda err=str(e): messagebox.showerror("Encryption Failed", f"Could not encrypt PDF:\n{err}"))

        threading.Thread(target=worker, daemon=True).start()

    def _execute_unlock(self):
        src_str = self.sec_file_var.get().strip()
        pwd = self.sec_pass_var.get()
        if not src_str or not Path(src_str).exists():
            messagebox.showwarning("Missing File", "Select or drop an encrypted PDF file first.")
            return
        if not pwd:
            messagebox.showwarning("Missing Password", "Enter the current PDF password first.")
            return

        src = Path(src_str)
        out_path = filedialog.asksaveasfilename(
            defaultextension=".pdf",
            filetypes=[("PDF File", "*.pdf")],
            initialfile=f"{src.stem}_unlocked.pdf",
        )
        if not out_path:
            return

        def worker():
            try:
                reader = PdfReader(str(src))
                if reader.is_encrypted:
                    if reader.decrypt(pwd) == 0:
                        self.log("ERROR: Incorrect password.")
                        self.after(0, lambda: messagebox.showerror("Unlock Failed", "Incorrect password! Unable to decrypt the PDF."))
                        return

                writer = PdfWriter()
                for p in reader.pages:
                    writer.add_page(p)

                with open(out_path, "wb") as f:
                    writer.write(f)

                self.log(f"SUCCESS: Unlocked PDF saved -> {out_path}")
                self.after(0, lambda: messagebox.showinfo("Success", f"Unlocked PDF saved to:\n{out_path}"))
            except Exception as e:
                self.log(f"ERROR unlocking PDF: {e}")
                self.after(0, lambda err=str(e): messagebox.showerror("Unlock Failed", f"Could not unlock PDF:\n{err}"))

        threading.Thread(target=worker, daemon=True).start()

    # =========================================================================
    # TAB 5: EXTRACT TEXT / OCR
    # =========================================================================
    def _build_ocr_tab(self):
        self.ocr_file_var = tk.StringVar()
        self.use_ocr_var = tk.BooleanVar(value=True)

        r1 = ttk.Frame(self.tab_ocr)
        r1.pack(fill="x", pady=6)
        ttk.Label(r1, text="PDF File (or drop here):").pack(side="left")
        ttk.Entry(r1, textvariable=self.ocr_file_var, width=55).pack(side="left", padx=8, fill="x", expand=True)
        ttk.Button(
            r1,
            text="Browse...",
            style="Secondary.TButton",
            command=lambda: self.ocr_file_var.set(filedialog.askopenfilename(filetypes=[("PDF Files", "*.pdf")])),
        ).pack(side="right")

        r2 = ttk.Frame(self.tab_ocr)
        r2.pack(fill="x", pady=6)
        ttk.Checkbutton(
            r2,
            text="Enable Tesseract OCR fallback for scanned image pages",
            variable=self.use_ocr_var,
        ).pack(side="left")
        ttk.Button(
            r2,
            text="Extract Text & Save .TXT",
            style="Accent.TButton",
            command=lambda: self.run_in_thread(self._execute_ocr),
        ).pack(side="right")

        self.ocr_preview = tk.Text(
            self.tab_ocr, height=14, bg=self.bg_panel, fg=self.fg_text, font=("Consolas", 9), relief="flat"
        )
        self.ocr_preview.pack(fill="both", expand=True, pady=(8, 0))

    def _execute_ocr(self):
        src = Path(self.ocr_file_var.get())
        if not src.exists():
            self.log("Select or drop a PDF file first.")
            return
        self.log(f"Extracting text from {src.name}...")
        reader = PdfReader(str(src))
        chunks = []

        for idx, page in enumerate(reader.pages, start=1):
            txt = (page.extract_text() or "").strip()
            if txt:
                chunks.append(f"--- Page {idx} ---" + chr(10) + txt)
            elif self.use_ocr_var.get() and OCR_AVAILABLE:
                ocr_texts = []
                for img_file in page.images:
                    nparr = np.frombuffer(img_file.data, np.uint8)
                    img = cv2.imdecode(nparr, cv2.IMREAD_GRAYSCALE)
                    if img is not None:
                        thresh = cv2.threshold(img, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
                        ocr_texts.append(pytesseract.image_to_string(thresh))
                body = chr(10).join(ocr_texts).strip() or "[No text detected]"
                chunks.append(f"--- Page {idx} (OCR) ---" + chr(10) + body)
            else:
                chunks.append(f"--- Page {idx} ---" + chr(10) + "[Scanned image page]")

        sep = chr(10) + chr(10)
        result = sep.join(chunks)
        self.ocr_preview.delete("1.0", "end")
        self.ocr_preview.insert("1.0", result[:15000])

        out_txt = filedialog.asksaveasfilename(defaultextension=".txt", initialfile=f"{src.stem}.txt")
        if out_txt:
            Path(out_txt).write_text(result, encoding="utf-8")
            self.log(f"Saved extracted text -> {out_txt}")

    # =========================================================================
    # TAB 6: BATCH FOLDER SEARCH + EXCEL EXPORT
    # =========================================================================
    def _build_search_tab(self):
        self.search_dir_var = tk.StringVar()
        self.search_query_var = tk.StringVar()

        r1 = ttk.Frame(self.tab_search)
        r1.pack(fill="x", pady=4)
        ttk.Label(r1, text="Folder (or drop folder):").pack(side="left")
        ttk.Entry(r1, textvariable=self.search_dir_var, width=55).pack(side="left", padx=8, fill="x", expand=True)
        ttk.Button(
            r1,
            text="Browse Folder...",
            style="Secondary.TButton",
            command=lambda: self.search_dir_var.set(filedialog.askdirectory()),
        ).pack(side="right")

        r2 = ttk.Frame(self.tab_search)
        r2.pack(fill="x", pady=6)
        ttk.Label(r2, text="Keyword / Regex:").pack(side="left")
        ttk.Entry(r2, textvariable=self.search_query_var, width=40).pack(side="left", padx=8)
        ttk.Button(
            r2,
            text="Search All PDFs & Export Excel",
            style="Accent.TButton",
            command=lambda: self.run_in_thread(self._execute_search),
        ).pack(side="right")

        cols = ("File", "Page", "Snippet")
        self.search_tree = ttk.Treeview(self.tab_search, columns=cols, show="headings")
        self.search_tree.heading("File", text="PDF File")
        self.search_tree.heading("Page", text="Page")
        self.search_tree.heading("Snippet", text="Context Match")
        self.search_tree.column("File", width=220)
        self.search_tree.column("Page", width=60, anchor="center")
        self.search_tree.column("Snippet", width=550)
        self.search_tree.pack(fill="both", expand=True, pady=(6, 0))

    def _execute_search(self):
        folder = Path(self.search_dir_var.get())
        query = self.search_query_var.get().strip()
        if not folder.exists() or not query:
            self.log("Select or drop a folder and enter a search keyword/regex.")
            return

        for row in self.search_tree.get_children():
            self.search_tree.delete(row)

        pdfs = list(folder.rglob("*.pdf"))
        self.log(f"Searching {len(pdfs)} PDFs for '{query}'...")
        pattern = re.compile(query, re.IGNORECASE)
        matches = []

        for pdf in pdfs:
            try:
                reader = PdfReader(str(pdf))
                if reader.is_encrypted:
                    continue
                for page_num, page in enumerate(reader.pages, start=1):
                    text = page.extract_text() or ""
                    for m in pattern.finditer(text):
                        start = max(0, m.start() - 35)
                        end = min(len(text), m.end() + 35)
                        snippet = f"...{text[start:end].replace(chr(10), ' ').strip()}..."
                        matches.append({"File": pdf.name, "Folder": str(pdf.parent), "Page": page_num, "Snippet": snippet})
                        self.search_tree.insert("", "end", values=(pdf.name, page_num, snippet))
            except Exception:
                continue

        self.log(f"Found {len(matches)} matches across {len(pdfs)} PDFs.")
        if matches:
            out_xlsx = folder / "pdf_search_results.xlsx"
            pd.DataFrame(matches).to_excel(out_xlsx, index=False)
            self.log(f"Exported results to Excel -> {out_xlsx}")


if __name__ == "__main__":
    app = DarkPDFStudio()
    app.mainloop()
