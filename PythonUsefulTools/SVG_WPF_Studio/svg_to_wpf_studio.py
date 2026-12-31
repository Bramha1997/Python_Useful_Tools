import ctypes
import http.server
import json
import os
import re
import socketserver
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser
import xml.etree.ElementTree as ET
from pathlib import Path

import win32api
import win32con
import win32gui

from svg_wpf_engine import (
    _fmt,
    _strip_ns,
    bake_path_transform,
    collect_gradients,
    mat_identity,
    mat_multiply,
    normalize_wpf_color,
    parse_style_string,
    parse_transform_attr,
)

# ==========================================
# CONFIGURATION
# ==========================================
PORT = 8766
HOTKEY_ID_CONVERT = 101  # Ctrl + Shift + X

state = {
    "folder": str(Path.home()),
    "icons": [],
}
state_lock = threading.Lock()


# ==========================================
# 1. SHAPE & LAYER EXTRACTOR (WITH BAKING & GRADIENTS)
# ==========================================
def _get_float(el: ET.Element, attr: str, default: float = 0.0) -> float:
    val = el.attrib.get(attr, "")
    val = re.sub(r"[a-zA-Z%]+$", "", val.strip())
    try:
        return float(val)
    except ValueError:
        return default


def _rect_to_path(el: ET.Element) -> str:
    x, y = _get_float(el, "x"), _get_float(el, "y")
    w, h = _get_float(el, "width"), _get_float(el, "height")
    rx, ry = _get_float(el, "rx"), _get_float(el, "ry")

    if rx == 0 and ry > 0:
        rx = ry
    if ry == 0 and rx > 0:
        ry = rx
    rx = min(rx, w / 2.0)
    ry = min(ry, h / 2.0)

    if rx <= 0 and ry <= 0:
        return f"M {_fmt(x)},{_fmt(y)} H {_fmt(x + w)} V {_fmt(y + h)} H {_fmt(x)} Z"

    return (
        f"M {_fmt(x + rx)},{_fmt(y)} H {_fmt(x + w - rx)} "
        f"A {_fmt(rx)},{_fmt(ry)} 0 0 1 {_fmt(x + w)},{_fmt(y + ry)} "
        f"V {_fmt(y + h - ry)} "
        f"A {_fmt(rx)},{_fmt(ry)} 0 0 1 {_fmt(x + w - rx)},{_fmt(y + h)} "
        f"H {_fmt(x + rx)} "
        f"A {_fmt(rx)},{_fmt(ry)} 0 0 1 {_fmt(x)},{_fmt(y + h - ry)} "
        f"V {_fmt(y + ry)} "
        f"A {_fmt(rx)},{_fmt(ry)} 0 0 1 {_fmt(x + rx)},{_fmt(y)} Z"
    )


def _circle_to_path(el: ET.Element) -> str:
    cx, cy, r = _get_float(el, "cx"), _get_float(el, "cy"), _get_float(el, "r")
    return (
        f"M {_fmt(cx - r)},{_fmt(cy)} "
        f"A {_fmt(r)},{_fmt(r)} 0 1 0 {_fmt(cx + r)},{_fmt(cy)} "
        f"A {_fmt(r)},{_fmt(r)} 0 1 0 {_fmt(cx - r)},{_fmt(cy)} Z"
    )


def _ellipse_to_path(el: ET.Element) -> str:
    cx, cy = _get_float(el, "cx"), _get_float(el, "cy")
    rx, ry = _get_float(el, "rx"), _get_float(el, "ry")
    return (
        f"M {_fmt(cx - rx)},{_fmt(cy)} "
        f"A {_fmt(rx)},{_fmt(ry)} 0 1 0 {_fmt(cx + rx)},{_fmt(cy)} "
        f"A {_fmt(rx)},{_fmt(ry)} 0 1 0 {_fmt(cx - rx)},{_fmt(cy)} Z"
    )


def _line_to_path(el: ET.Element) -> str:
    x1, y1 = _get_float(el, "x1"), _get_float(el, "y1")
    x2, y2 = _get_float(el, "x2"), _get_float(el, "y2")
    return f"M {_fmt(x1)},{_fmt(y1)} L {_fmt(x2)},{_fmt(y2)}"


def _poly_to_path(el: ET.Element, close: bool) -> str:
    raw = el.attrib.get("points", "")
    nums = [n for n in re.split(r"[\s,]+", raw.strip()) if n]
    if len(nums) < 4:
        return ""
    pts = [f"M {nums[0]},{nums[1]}"]
    for i in range(2, len(nums) - 1, 2):
        pts.append(f"L {nums[i]},{nums[i + 1]}")
    if close:
        pts.append("Z")
    return " ".join(pts)


def resolve_attrs(el: ET.Element, inherited: dict) -> dict:
    style_dict = parse_style_string(el.attrib.get("style", ""))
    resolved = dict(inherited)
    for prop in ("fill", "stroke", "stroke-width", "opacity", "fill-opacity", "stroke-opacity"):
        if prop in style_dict:
            resolved[prop] = style_dict[prop]
        elif prop in el.attrib:
            resolved[prop] = el.attrib[prop]
    return resolved


def parse_paint(paint_val: str | None, opacity: float, gradients: dict):
    """Returns ('solid', '#AARRGGBB') or ('gradient', grad_dict) or (None, None)."""
    if not paint_val:
        return (None, None)
    val = paint_val.strip()
    if val.lower() in {"none", "transparent"}:
        return (None, None)

    url_match = re.fullmatch(r"url\(\s*['\"]?#([^)'\"]+)['\"]?\s*\)", val, re.IGNORECASE)
    if url_match:
        gid = url_match.group(1)
        if gid in gradients:
            return ("gradient", gradients[gid])
        return ("solid", "#000000")

    return ("solid", normalize_wpf_color(val, opacity))


def extract_baked_layers(element: ET.Element, layers: list, gradients: dict, parent_mat=None, inherited=None):
    if parent_mat is None:
        parent_mat = mat_identity()
    if inherited is None:
        inherited = {"fill": "#000000", "stroke": "none", "stroke-width": "1", "opacity": "1"}

    local_mat = parse_transform_attr(element.attrib.get("transform", ""))
    current_mat = mat_multiply(parent_mat, local_mat)
    current_style = resolve_attrs(element, inherited)

    tag = _strip_ns(element.tag)
    if tag in {"defs", "clippath", "mask", "symbol", "lineargradient", "radialgradient"}:
        return

    if tag in {"g", "svg"}:
        for child in element:
            extract_baked_layers(child, layers, gradients, current_mat, current_style)
        return

    d_str = ""
    if tag == "path":
        d_str = re.sub(r"\s+", " ", element.attrib.get("d", "")).strip()
    elif tag == "rect":
        d_str = _rect_to_path(element)
    elif tag == "circle":
        d_str = _circle_to_path(element)
    elif tag == "ellipse":
        d_str = _ellipse_to_path(element)
    elif tag == "line":
        d_str = _line_to_path(element)
    elif tag == "polygon":
        d_str = _poly_to_path(element, close=True)
    elif tag == "polyline":
        d_str = _poly_to_path(element, close=False)

    if not d_str:
        return

    # Bake matrix transforms directly into coordinates (no <MatrixTransform> needed!)
    baked_data = bake_path_transform(d_str, current_mat)

    base_op = float(current_style.get("opacity", 1.0) or 1.0)
    fill_op = base_op * float(current_style.get("fill-opacity", 1.0) or 1.0)
    stroke_op = base_op * float(current_style.get("stroke-opacity", 1.0) or 1.0)

    fill_kind, fill_val = parse_paint(current_style.get("fill"), fill_op, gradients)
    stroke_kind, stroke_val = parse_paint(current_style.get("stroke"), stroke_op, gradients)

    if fill_kind is None and stroke_kind is None:
        return

    sw = re.sub(r"[a-zA-Z%]+$", "", str(current_style.get("stroke-width", "1")).strip()) or "1"

    layers.append({
        "data": baked_data,
        "fill_kind": fill_kind,
        "fill_val": fill_val,
        "stroke_kind": stroke_kind,
        "stroke_val": stroke_val,
        "stroke_width": sw,
    })


# ==========================================
# 2. WPF XAML & GRADIENT BRUSH FORMATTER
# ==========================================
def format_gradient_brush_xaml(grad: dict, indent: str) -> str:
    stops_xml = "\n".join(
        f'{indent}    <GradientStop Color="{col}" Offset="{_fmt(off)}" />'
        for off, col in grad["stops"]
    )
    if grad["type"] == "linear":
        return (
            f'{indent}<LinearGradientBrush StartPoint="{grad["start"]}" EndPoint="{grad["end"]}">\n'
            f"{stops_xml}\n"
            f"{indent}</LinearGradientBrush>"
        )
    else:
        return (
            f'{indent}<RadialGradientBrush Center="{grad["center"]}" '
            f'GradientOrigin="{grad["origin"]}" RadiusX="{grad["radius"]}" RadiusY="{grad["radius"]}">\n'
            f"{stops_xml}\n"
            f"{indent}</RadialGradientBrush>"
        )


def build_drawing_group_xaml(layers: list, indent: str = "    ") -> str:
    lines = [f"{indent}<DrawingGroup>"]
    for layer in layers:
        f_kind, f_val = layer["fill_kind"], layer["fill_val"]
        s_kind, s_val = layer["stroke_kind"], layer["stroke_val"]

        brush_attr = f' Brush="{f_val}"' if f_kind == "solid" else ""
        needs_child_tags = (f_kind == "gradient") or (s_kind is not None)

        if not needs_child_tags:
            lines.append(f'{indent}    <GeometryDrawing{brush_attr} Geometry="{layer["data"]}" />')
            continue

        lines.append(f'{indent}    <GeometryDrawing{brush_attr} Geometry="{layer["data"]}">')
        if f_kind == "gradient":
            lines.append(f"{indent}        <GeometryDrawing.Brush>")
            lines.append(format_gradient_brush_xaml(f_val, indent + "            "))
            lines.append(f"{indent}        </GeometryDrawing.Brush>")

        if s_kind == "solid":
            lines.append(f"{indent}        <GeometryDrawing.Pen>")
            lines.append(f'{indent}            <Pen Brush="{s_val}" Thickness="{layer["stroke_width"]}" />')
            lines.append(f"{indent}        </GeometryDrawing.Pen>")
        elif s_kind == "gradient":
            lines.append(f"{indent}        <GeometryDrawing.Pen>")
            lines.append(f'{indent}            <Pen Thickness="{layer["stroke_width"]}">')
            lines.append(f"{indent}                <Pen.Brush>")
            lines.append(format_gradient_brush_xaml(s_val, indent + "                    "))
            lines.append(f"{indent}                </Pen.Brush>")
            lines.append(f"{indent}            </Pen>")
            lines.append(f"{indent}        </GeometryDrawing.Pen>")

        lines.append(f"{indent}    </GeometryDrawing>")

    lines.append(f"{indent}</DrawingGroup>")
    return "\n".join(lines)


def make_xaml_key(name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9]+", " ", Path(name).stem).title().replace(" ", "")
    if not clean or clean[0].isdigit():
        clean = "Icon" + clean
    return clean


def convert_svg_to_wpf(svg_text: str, name: str = "Icon") -> dict:
    try:
        root = ET.fromstring(svg_text.strip())
        if _strip_ns(root.tag) != "svg":
            return {"ok": False, "error": "Root tag is not <svg>"}

        gradients = collect_gradients(root)
        layers = []
        extract_baked_layers(root, layers, gradients)

        if not layers:
            return {"ok": False, "error": "No visible vector shapes or paths found in SVG."}

        base_key = make_xaml_key(name)
        has_gradient = any(l["fill_kind"] == "gradient" or l["stroke_kind"] == "gradient" for l in layers)
        distinct_solids = {
            l["fill_val"] for l in layers if l["fill_kind"] == "solid"
        } | {
            l["stroke_val"] for l in layers if l["stroke_kind"] == "solid"
        }
        is_rich = has_gradient or len(distinct_solids) > 1 or any(l["stroke_kind"] is not None for l in layers)

        # 1. Baked Monochrome <Path> (zero MatrixTransform wrappers!)
        combined_data = " ".join(l["data"] for l in layers).strip()
        if len(layers) == 1 and layers[0]["fill_kind"] == "gradient":
            grad_xml = format_gradient_brush_xaml(layers[0]["fill_val"], "        ")
            path_xaml = (
                f'<Path Data="{combined_data}" Stretch="Uniform">\n'
                f"    <Path.Fill>\n{grad_xml}\n    </Path.Fill>\n"
                f"</Path>"
            )
        else:
            path_xaml = (
                f'<Path Data="{combined_data}"\n'
                f'      Fill="{{DynamicResource PrimaryBrush}}"\n'
                f'      Stretch="Uniform" />'
            )

        # 2. Multi-Color / Gradient <DrawingGroup> & <DrawingImage>
        dg_body = build_drawing_group_xaml(layers, indent="    ")
        drawing_image_xaml = (
            f'<DrawingImage x:Key="{base_key}DrawingImage">\n'
            f"    <DrawingImage.Drawing>\n"
            f'{build_drawing_group_xaml(layers, indent="        ")}\n'
            f"    </DrawingImage.Drawing>\n"
            f"</DrawingImage>"
        )

        smart_resource = (
            drawing_image_xaml
            if is_rich
            else f'<StreamGeometry x:Key="{base_key}Geometry">{combined_data}</StreamGeometry>'
        )

        return {
            "ok": True,
            "name": name,
            "key": base_key,
            "svg": svg_text.strip(),
            "is_rich": is_rich,
            "has_gradient": has_gradient,
            "layer_count": len(layers),
            "path_data": combined_data,
            "path_xaml": path_xaml,
            "drawing_group_xaml": dg_body.strip(),
            "drawing_image_xaml": drawing_image_xaml,
            "resource_xaml": smart_resource,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def generate_resource_dictionary(icons: list) -> str:
    lines = [
        '<ResourceDictionary xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"',
        '                    xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml">',
        "",
    ]
    used_keys = set()
    for item in icons:
        key = item["key"]
        if key in used_keys:
            key = f"{key}_{len(used_keys)}"
        used_keys.add(key)

        lines.append(f'    <!-- {item["name"]} ({item["layer_count"]} layer(s)) -->')
        if item["is_rich"]:
            entry = item["drawing_image_xaml"].replace(
                f'x:Key="{item["key"]}DrawingImage"', f'x:Key="{key}DrawingImage"'
            )
            for l in entry.splitlines():
                lines.append(f"    {l}")
        else:
            lines.append(f'    <StreamGeometry x:Key="{key}Geometry">{item["path_data"]}</StreamGeometry>')
        lines.append("")

    lines.append("</ResourceDictionary>")
    return "\n".join(lines)


# ==========================================
# 3. CLIPBOARD HELPER (pywin32)
# ==========================================
def copy_to_clipboard(text: str):
    import win32clipboard
    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
    finally:
        win32clipboard.CloseClipboard()


def get_clipboard_text() -> str:
    import win32clipboard
    win32clipboard.OpenClipboard()
    try:
        if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
            return win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
    finally:
        win32clipboard.CloseClipboard()
    return ""


# ==========================================
# 4. LOCAL WEB VISUAL GALLERY (http.server)
# ==========================================
GALLERY_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>SVG to WPF XAML Gallery</title>
<style>
  :root { --bg: #11111b; --card: #1e1e2e; --border: #313244; --text: #cdd6f4; --accent: #89b4fa; }
  body.light { --bg: #f4f4f8; --card: #ffffff; --border: #d0d0dc; --text: #1e1e2e; --accent: #1d4ed8; }
  body { font-family: 'Segoe UI', sans-serif; background: var(--bg); color: var(--text); margin: 0; padding: 20px; }
  header { display: flex; gap: 12px; align-items: center; margin-bottom: 20px; flex-wrap: wrap; }
  h2 { margin: 0; color: var(--accent); font-size: 20px; }
  input { padding: 8px 12px; border-radius: 6px; border: 1px solid var(--border); background: var(--card); color: var(--text); width: 260px; }
  button { padding: 8px 14px; border-radius: 6px; border: 1px solid var(--border); background: var(--card); color: var(--text); cursor: pointer; font-weight: 600; }
  button:hover { border-color: var(--accent); }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 14px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 14px; display: flex; flex-direction: column; align-items: center; text-align: center; transition: 0.15s; position: relative; }
  .card:hover { border-color: var(--accent); transform: translateY(-2px); }
  .badge { position: absolute; top: 8px; right: 8px; font-size: 10px; padding: 2px 6px; border-radius: 4px; background: rgba(137, 180, 250, 0.18); color: var(--accent); font-weight: bold; }
  .preview { width: 52px; height: 52px; display: flex; align-items: center; justify-content: center; margin: 10px 0; }
  .preview svg { width: 44px; height: 44px; }
  .name { font-size: 12px; font-weight: 600; word-break: break-all; margin-bottom: 10px; }
  .actions { display: flex; gap: 5px; width: 100%; }
  .actions button { flex: 1; font-size: 11px; padding: 5px 4px; }
  #toast { position: fixed; bottom: 20px; right: 20px; background: var(--accent); color: #11111b; padding: 10px 16px; border-radius: 6px; display: none; font-weight: 700; }
</style>
</head>
<body>
  <header>
    <h2>SVG -> WPF XAML Studio Gallery</h2>
    <input id="search" type="text" placeholder="Filter icons by name..." oninput="render()" />
    <button onclick="document.body.classList.toggle('light')">Toggle Light / Dark</button>
    <button onclick="copyAllDict()">Copy Full ResourceDictionary.xaml</button>
    <span id="count" style="font-size:13px; opacity:0.8;"></span>
  </header>
  <div id="grid" class="grid"></div>
  <div id="toast">Copied to clipboard!</div>
<script>
let icons = [];
function showToast(msg) {
  const t = document.getElementById('toast');
  t.innerText = msg;
  t.style.display = 'block';
  setTimeout(() => t.style.display = 'none', 2200);
}
async function loadIcons() {
  const res = await fetch('/api/icons');
  icons = await res.json();
  render();
}
function getFiltered() {
  const q = document.getElementById('search').value.toLowerCase();
  return icons.filter(i => i.name.toLowerCase().includes(q));
}
function render() {
  const filtered = getFiltered();
  document.getElementById('count').innerText = `${filtered.length} icons`;
  document.getElementById('grid').innerHTML = filtered.map((item, idx) => `
    <div class="card">
      <span class="badge">${item.has_gradient ? 'Gradient' : (item.is_rich ? 'Multi-Color' : 'Baked Path')}</span>
      <div class="preview">${item.svg}</div>
      <div class="name">${item.name}</div>
      <div class="actions">
        <button onclick="copyItem(${idx}, 'path_xaml')">&lt;Path&gt;</button>
        <button onclick="copyItem(${idx}, 'drawing_group_xaml')">DrawingGroup</button>
        <button onclick="copyItem(${idx}, 'resource_xaml')">Resource</button>
      </div>
    </div>
  `).join('');
}
function copyItem(idx, field) {
  const item = getFiltered()[idx];
  navigator.clipboard.writeText(item[field]);
  showToast(`Copied ${item.name} (${field})`);
}
async function copyAllDict() {
  const res = await fetch('/api/dictionary');
  const txt = await res.text();
  navigator.clipboard.writeText(txt);
  showToast('Copied full WPF ResourceDictionary.xaml!');
}
loadIcons();
</script>
</body>
</html>"""


class GalleryHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _safe_write(self, body: bytes, content_type: str):
        try:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass  # Browser closed or refreshed tab early; safe to ignore

    def do_GET(self):
        if self.path == "/":
            self._safe_write(GALLERY_HTML.encode("utf-8"), "text/html; charset=utf-8")
        elif self.path == "/api/icons":
            with state_lock:
                body = json.dumps(state["icons"]).encode("utf-8")
            self._safe_write(body, "application/json")
        elif self.path == "/api/dictionary":
            with state_lock:
                dict_xaml = generate_resource_dictionary(state["icons"])
            self._safe_write(dict_xaml.encode("utf-8"), "application/xml; charset=utf-8")


def start_web_gallery():
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("127.0.0.1", PORT), GalleryHandler) as httpd:
        httpd.serve_forever()


# ==========================================
# 5. DESKTOP STUDIO WINDOW (tkinter)
# ==========================================
class SvgStudioWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("SVG to WPF Studio (Baked Coordinates + Gradients + Multi-Color)")
        self.root.geometry("1080x740")
        self.root.configure(bg="#1e1e2e")
        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)
        self.build_ui()

    def build_ui(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background="#1e1e2e")
        style.configure("TLabel", background="#1e1e2e", foreground="#cdd6f4", font=("Segoe UI", 10))
        style.configure("TButton", font=("Segoe UI", 9, "bold"), padding=6)

        toolbar = ttk.Frame(self.root, padding=10)
        toolbar.pack(fill="x")

        ttk.Button(toolbar, text="Open SVG Folder...", command=self.pick_folder).pack(side="left", padx=4)
        ttk.Button(toolbar, text="Paste SVG from Clipboard", command=self.paste_svg).pack(side="left", padx=4)
        ttk.Button(toolbar, text="Export ResourceDictionary.xaml", command=self.export_dictionary).pack(side="left", padx=4)
        ttk.Button(
            toolbar,
            text="Open Web Visual Gallery",
            command=lambda: webbrowser.open(f"http://127.0.0.1:{PORT}"),
        ).pack(side="right", padx=4)

        paned = ttk.PanedWindow(self.root, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        left_frame = ttk.Frame(paned)
        paned.add(left_frame, weight=1)

        ttk.Label(left_frame, text="Loaded SVG Icons:").pack(anchor="w", pady=(0, 4))
        self.listbox = tk.Listbox(
            left_frame,
            bg="#181825",
            fg="#cdd6f4",
            selectbackground="#89b4fa",
            selectforeground="#11111b",
            font=("Consolas", 10),
            relief="flat",
        )
        self.listbox.pack(fill="both", expand=True)
        self.listbox.bind("<<ListboxSelect>>", self.on_select_icon)

        right_frame = ttk.Frame(paned)
        paned.add(right_frame, weight=3)

        hdr1 = ttk.Frame(right_frame)
        hdr1.pack(fill="x")
        ttk.Label(hdr1, text="1. Baked WPF <Path> (Coordinates Transformed Directly):").pack(side="left")
        ttk.Button(hdr1, text="Copy <Path>", command=lambda: self.copy_box(self.path_box)).pack(side="right", pady=2)

        self.path_box = tk.Text(
            right_frame, height=6, bg="#181825", fg="#a6e3a1", font=("Consolas", 10), relief="flat", wrap="word"
        )
        self.path_box.pack(fill="x", pady=(2, 8))

        hdr2 = ttk.Frame(right_frame)
        hdr2.pack(fill="x")
        ttk.Label(hdr2, text="2. Multi-Color & Gradient <DrawingImage> / <DrawingGroup>:").pack(side="left")
        ttk.Button(hdr2, text="Copy <DrawingImage>", command=lambda: self.copy_box(self.dg_box)).pack(side="right", pady=2)

        self.dg_box = tk.Text(
            right_frame, height=10, bg="#181825", fg="#89b4fa", font=("Consolas", 10), relief="flat", wrap="word"
        )
        self.dg_box.pack(fill="x", pady=(2, 8))

        hdr3 = ttk.Frame(right_frame)
        hdr3.pack(fill="x")
        ttk.Label(hdr3, text="3. Raw SVG Input (Edit & Click Convert):").pack(side="left")
        ttk.Button(hdr3, text="Convert Raw SVG", command=self.convert_from_raw_box).pack(side="right", pady=2)

        self.svg_box = tk.Text(
            right_frame, height=8, bg="#181825", fg="#f9e2af", font=("Consolas", 10), relief="flat", wrap="word"
        )
        self.svg_box.pack(fill="both", expand=True, pady=(2, 0))

    def hide_window(self):
        self.root.withdraw()

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def pick_folder(self):
        folder = filedialog.askdirectory(initialdir=state["folder"])
        if not folder:
            return
        state["folder"] = folder
        loaded = []
        for p in sorted(Path(folder).glob("*.svg")):
            res = convert_svg_to_wpf(p.read_text(encoding="utf-8", errors="ignore"), p.name)
            if res["ok"]:
                loaded.append(res)

        with state_lock:
            state["icons"] = loaded

        self.refresh_list()
        if loaded:
            self.listbox.selection_set(0)
            self.display_item(loaded[0])
        else:
            messagebox.showinfo("No Valid SVGs", "No convertible .svg files found in that folder.")

    def refresh_list(self):
        self.listbox.delete(0, tk.END)
        with state_lock:
            for item in state["icons"]:
                tag = "[Grad]" if item["has_gradient"] else ("[Multi]" if item["is_rich"] else "[Baked]")
                self.listbox.insert(tk.END, f"{tag} {item['name']}")

    def on_select_icon(self, event=None):
        sel = self.listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        with state_lock:
            if idx < len(state["icons"]):
                self.display_item(state["icons"][idx])

    def display_item(self, item: dict):
        self.path_box.delete("1.0", tk.END)
        self.path_box.insert("1.0", item["path_xaml"])

        self.dg_box.delete("1.0", tk.END)
        self.dg_box.insert("1.0", item["drawing_image_xaml"])

        self.svg_box.delete("1.0", tk.END)
        self.svg_box.insert("1.0", item["svg"])

    def paste_svg(self):
        clip = get_clipboard_text()
        if "<svg" not in clip.lower():
            messagebox.showwarning("Clipboard", "Clipboard does not contain <svg> markup.")
            return
        res = convert_svg_to_wpf(clip, "ClipboardIcon.svg")
        if res["ok"]:
            with state_lock:
                state["icons"].insert(0, res)
            self.refresh_list()
            self.listbox.selection_set(0)
            self.display_item(res)
        else:
            messagebox.showerror("Conversion Error", res["error"])

    def convert_from_raw_box(self):
        raw = self.svg_box.get("1.0", tk.END).strip()
        res = convert_svg_to_wpf(raw, "CustomSvg.svg")
        if res["ok"]:
            self.display_item(res)
        else:
            messagebox.showerror("Invalid SVG", res["error"])

    def copy_box(self, widget: tk.Text):
        txt = widget.get("1.0", tk.END).strip()
        if txt:
            copy_to_clipboard(txt)

    def export_dictionary(self):
        with state_lock:
            if not state["icons"]:
                messagebox.showwarning("Empty", "Load a folder of SVG files first.")
                return
            xaml_content = generate_resource_dictionary(state["icons"])

        save_path = filedialog.asksaveasfilename(
            defaultextension=".xaml",
            initialfile="Icons.ResourceDictionary.xaml",
            filetypes=[("XAML ResourceDictionary", "*.xaml")],
        )
        if save_path:
            Path(save_path).write_text(xaml_content, encoding="utf-8")
            messagebox.showinfo("Exported", f"Saved {len(state['icons'])} icons to:\n{save_path}")


# ==========================================
# 6. SYSTEM TRAY & HOTKEY (Ctrl + Shift + X)
# ==========================================
class TrayController:
    def __init__(self, studio: SvgStudioWindow, tk_root: tk.Tk):
        self.studio = studio
        self.tk_root = tk_root
        self.hwnd = None
        self.notify_id = None

    def start(self):
        threading.Thread(target=self._tray_loop, daemon=True).start()

    def _tray_loop(self):
        wc = win32gui.WNDCLASS()
        hinst = wc.hInstance = win32api.GetModuleHandle(None)
        wc.lpszClassName = "SvgWpfTrayClass"
        wc.lpfnWndProc = self.wnd_proc
        atom = win32gui.RegisterClass(wc)

        self.hwnd = win32gui.CreateWindow(atom, "SvgWpfTray", 0, 0, 0, 0, 0, 0, 0, hinst, None)
        ctypes.windll.user32.RegisterHotKey(
            self.hwnd, HOTKEY_ID_CONVERT, win32con.MOD_CONTROL | win32con.MOD_SHIFT, ord("X")
        )

        hicon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        self.notify_id = (self.hwnd, 0, flags, win32con.WM_USER + 30, hicon, "SVG to WPF Studio (Ctrl+Shift+X)")
        win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, self.notify_id)
        win32gui.PumpMessages()

    def quick_convert_hotkey(self):
        clip = get_clipboard_text()
        if "<svg" in clip.lower():
            res = convert_svg_to_wpf(clip, "QuickHotkeyIcon.svg")
            if res["ok"]:
                out_xaml = res["drawing_group_xaml"] if res["is_rich"] else res["path_xaml"]
                copy_to_clipboard(out_xaml)
                with state_lock:
                    state["icons"].insert(0, res)
                self.tk_root.after(0, lambda: (self.studio.refresh_list(), self.studio.display_item(res)))
                return
        self.tk_root.after(0, self.studio.show_window)

    def wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_HOTKEY and wparam == HOTKEY_ID_CONVERT:
            self.quick_convert_hotkey()
        elif msg == win32con.WM_USER + 30:
            if lparam == win32con.WM_LBUTTONDBLCLK:
                self.tk_root.after(0, self.studio.show_window)
            elif lparam == win32con.WM_RBUTTONUP:
                self.show_menu()
        elif msg == win32con.WM_COMMAND:
            cmd = win32gui.LOWORD(wparam)
            if cmd == 2001:
                self.tk_root.after(0, self.studio.show_window)
            elif cmd == 2002:
                self.quick_convert_hotkey()
            elif cmd == 2003:
                webbrowser.open(f"http://127.0.0.1:{PORT}")
            elif cmd == 2004:
                win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, self.notify_id)
                self.tk_root.after(0, self.tk_root.quit)
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def show_menu(self):
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(menu, win32con.MF_STRING, 2001, "Open Desktop Studio")
        win32gui.AppendMenu(menu, win32con.MF_STRING, 2002, "Convert Clipboard SVG -> XAML (Ctrl+Shift+X)")
        win32gui.AppendMenu(menu, win32con.MF_STRING, 2003, "Open Web Icon Gallery")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, 2004, "Exit")

        pos = win32gui.GetCursorPos()
        win32gui.SetForegroundWindow(self.hwnd)
        win32gui.TrackPopupMenu(menu, win32con.TPM_LEFTALIGN, pos[0], pos[1], 0, self.hwnd, None)
        win32gui.PostMessage(self.hwnd, win32con.WM_NULL, 0, 0)


if __name__ == "__main__":
    threading.Thread(target=start_web_gallery, daemon=True).start()

    root = tk.Tk()
    app = SvgStudioWindow(root)
    tray = TrayController(app, root)
    tray.start()

    root.mainloop()
