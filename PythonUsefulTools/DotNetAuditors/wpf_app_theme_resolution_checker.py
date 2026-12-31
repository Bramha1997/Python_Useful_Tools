"""
================================================================================
XAML Theme Contrast Auditor & DPI Layout Simulator
================================================================================

HOW TO USE THIS TOOL:

1. GENERAL HELP
   View all commands:
     python wpf_app_theme_resolution_checker.py --help

   View options for a specific command:
     python wpf_app_theme_resolution_checker.py audit-theme --help
     python wpf_app_theme_resolution_checker.py capture-dpi --help

2. AUDIT XAML THEME CONTRAST (WCAG 2.1)
   Parses <Color> and <SolidColorBrush> hex codes from a ResourceDictionary
   and checks foreground/background contrast ratios.

   Basic check (default WCAG AA threshold = 4.5:1):
     python wpf_app_theme_resolution_checker.py audit-theme Path\To\DarkTheme.xaml

   Custom contrast ratio (3.0 = large text/icons, 7.0 = strict WCAG AAA):
     python wpf_app_theme_resolution_checker.py audit-theme Path\To\DarkTheme.xaml --min-ratio 7.0

3. CAPTURE DPI / RESOLUTION VIEWPORTS & DETECT CLIPPING
   Note: Launch your .NET desktop app first before running this command.
   Resizes the window across 100% (1920x1080), 125% (1536x864), 150% (1280x720),
   and Compact (1024x768) viewports, detects overflowing controls, and saves PNGs.

   Basic capture (saves to ./ui_audit_shots):
     python wpf_app_theme_resolution_checker.py capture-dpi WpfTaskManager.exe

   Save a clean baseline before making UI changes:
     python wpf_app_theme_resolution_checker.py capture-dpi WpfTaskManager.exe --output-dir ./baseline

   Compare after UI changes (generates *_DIFF.png if pixels shifted):
     python wpf_app_theme_resolution_checker.py capture-dpi WpfTaskManager.exe --output-dir ./after --baseline-dir ./baseline
================================================================================
"""

import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import defusedxml.ElementTree as ET
import numpy as np
import typer
import win32con
import win32gui
from PIL import Image, ImageChops
from pywinauto import Application
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

app = typer.Typer(help="XAML Theme Contrast Auditor & DPI Layout Simulator")
console = Console()

XAML_KEY_ATTR = "{http://schemas.microsoft.com/winfx/2006/xaml}Key"
HEX_PATTERN = re.compile(r"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


# ---------------------------------------------------------
# 1. Color & WCAG Contrast Math (NumPy)
# ---------------------------------------------------------
def parse_xaml_hex(hex_str: str) -> Tuple[np.ndarray, float]:
    """Converts #RRGGBB or #AARRGGBB into normalized RGB numpy array [0..1] and alpha."""
    cleaned = hex_str.strip().lstrip("#")
    if len(cleaned) == 8:
        alpha = int(cleaned[0:2], 16) / 255.0
        rgb_hex = cleaned[2:]
    elif len(cleaned) == 6:
        alpha = 1.0
        rgb_hex = cleaned
    else:
        raise ValueError(f"Unsupported hex format: {hex_str}")

    rgb = np.array(
        [int(rgb_hex[i : i + 2], 16) for i in (0, 2, 4)], dtype=np.float64
    ) / 255.0
    return rgb, alpha


def alpha_composite_over(fg_rgb: np.ndarray, fg_alpha: float, bg_rgb: np.ndarray) -> np.ndarray:
    """Blends semi-transparent foreground color over opaque background."""
    return fg_rgb * fg_alpha + bg_rgb * (1.0 - fg_alpha)


def relative_luminance(rgb: np.ndarray) -> float:
    """Calculates WCAG 2.1 relative luminance using vectorized numpy operations."""
    linear = np.where(
        rgb <= 0.03928,
        rgb / 12.92,
        ((rgb + 0.055) / 1.055) ** 2.4,
    )
    weights = np.array([0.2126, 0.7152, 0.0722])
    return float(np.dot(linear, weights))


def wcag_contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    """Computes exact WCAG contrast ratio (1.0 to 21.0) between two XAML hex colors."""
    bg_rgb, _ = parse_xaml_hex(bg_hex)
    fg_rgb, fg_alpha = parse_xaml_hex(fg_hex)

    if fg_alpha < 1.0:
        fg_rgb = alpha_composite_over(fg_rgb, fg_alpha, bg_rgb)

    lum1 = relative_luminance(fg_rgb)
    lum2 = relative_luminance(bg_rgb)
    lighter, darker = max(lum1, lum2), min(lum1, lum2)
    return (lighter + 0.05) / (darker + 0.05)


# ---------------------------------------------------------
# 2. XAML ResourceDictionary Parser (defusedxml)
# ---------------------------------------------------------
def extract_colors_from_xaml(xaml_path: Path) -> Dict[str, str]:
    """Extracts x:Key -> Hex color mappings from <Color> and <SolidColorBrush> tags."""
    tree = ET.parse(xaml_path)
    root = tree.getroot()
    colors: Dict[str, str] = {}

    for elem in root.iter():
        tag = elem.tag.split("}")[-1]
        key = elem.attrib.get(XAML_KEY_ATTR)
        if not key:
            continue

        if tag == "Color" and elem.text and HEX_PATTERN.match(elem.text.strip()):
            colors[key] = elem.text.strip()
        elif tag == "SolidColorBrush":
            color_val = elem.attrib.get("Color", "").strip()
            if HEX_PATTERN.match(color_val):
                colors[key] = color_val

    return colors


def auto_pair_brushes(colors: Dict[str, str]) -> List[Tuple[str, str, str, str]]:
    """
    Automatically pairs Background and Foreground keys sharing a semantic prefix
    (e.g., PrimaryBackground + PrimaryForeground, CardBg + CardFg).
    """
    pairs = []
    bg_keys = [k for k in colors if any(t in k.lower() for t in ("background", "bg", "surface"))]
    fg_keys = [k for k in colors if any(t in k.lower() for t in ("foreground", "fg", "text"))]

    for bg_k in bg_keys:
        prefix = re.sub(r"(background|bg|surface)", "", bg_k, flags=re.IGNORECASE).lower()
        matched = False
        for fg_k in fg_keys:
            fg_prefix = re.sub(r"(foreground|fg|text)", "", fg_k, flags=re.IGNORECASE).lower()
            if prefix and prefix == fg_prefix:
                pairs.append((fg_k, colors[fg_k], bg_k, colors[bg_k]))
                matched = True
        if not matched and prefix in ("", "window", "app", "page"):
            for fg_k in fg_keys:
                pairs.append((fg_k, colors[fg_k], bg_k, colors[bg_k]))

    return pairs


# ---------------------------------------------------------
# 3. CLI Commands
# ---------------------------------------------------------
@app.command("audit-theme")
def audit_theme(
    xaml_file: Path = typer.Argument(..., exists=True, help="Path to Theme ResourceDictionary (.xaml)"),
    min_ratio: float = typer.Option(4.5, help="Minimum WCAG AA contrast ratio (4.5 normal, 3.0 large text)"),
):
    """Parses XAML brushes/colors and checks WCAG 2.1 contrast ratios."""
    colors = extract_colors_from_xaml(xaml_file)
    if not colors:
        console.print(f"[yellow]No hex <Color> or <SolidColorBrush> entries found in {xaml_file}[/yellow]")
        raise typer.Exit()

    pairs = auto_pair_brushes(colors)
    if not pairs:
        console.print("[yellow]Found colors, but couldn't auto-match Background/Foreground key pairs.[/yellow]")
        for k, v in colors.items():
            console.print(f"  • {k}: [bold]{v}[/bold]")
        raise typer.Exit()

    table = Table(title=f"WCAG Contrast Audit — {xaml_file.name}")
    table.add_column("Foreground Key", style="cyan")
    table.add_column("FG Hex", style="dim")
    table.add_column("Background Key", style="magenta")
    table.add_column("BG Hex", style="dim")
    table.add_column("Ratio", justify="right", style="bold")
    table.add_column("WCAG Status", justify="center")

    failures = 0
    for fg_k, fg_hex, bg_k, bg_hex in pairs:
        ratio = wcag_contrast_ratio(fg_hex, bg_hex)
        if ratio >= 7.0:
            status = "[bold green]PASS (AAA)[/bold green]"
        elif ratio >= min_ratio:
            status = "[green]PASS (AA)[/green]"
        elif ratio >= 3.0:
            status = "[yellow]LARGE TEXT ONLY[/yellow]"
            failures += 1
        else:
            status = "[bold red]FAIL[/bold red]"
            failures += 1

        table.add_row(fg_k, fg_hex, bg_k, bg_hex, f"{ratio:.2f}:1", status)

    console.print(table)
    if failures:
        console.print(f"\n[bold red]Found {failures} contrast issue(s) below {min_ratio}:1.[/bold red]")
    else:
        console.print("\n[bold green]All paired theme brushes pass WCAG contrast checks![/bold green]")


@app.command("capture-dpi")
def capture_dpi(
    process_name: str = typer.Argument(..., help="Target executable name (e.g., WpfTaskManager.exe)"),
    output_dir: Path = typer.Option(Path("./ui_audit_shots"), help="Folder to save screenshots"),
    baseline_dir: Optional[Path] = typer.Option(None, help="Optional baseline folder to diff against"),
):
    """
    Attaches to a running WPF/WinUI window, simulates viewport/DPI scaling sizes,
    captures screenshots, and detects right/bottom edge clipping.
    """
    output_dir.mkdir(parents=True, exist_ok=True)

    viewports = [
        ("100pct_1920x1080", 1920, 1080),
        ("125pct_1536x864", 1536, 864),
        ("150pct_1280x720", 1280, 720),
        ("Compact_1024x768", 1024, 768),
    ]

    try:
        desktop = Application(backend="uia").connect(path=process_name)
        win_spec = desktop.top_window()
        win = win_spec.wrapper_object()
        hwnd = win.handle

        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win.set_focus()
    except Exception as exc:
        console.print(f"[bold red]Could not attach to '{process_name}':[/bold red] {exc}")
        raise typer.Exit(1)

    table = Table(title=f"DPI & Viewport Capture — {process_name}")
    table.add_column("Profile", style="cyan")
    table.add_column("Resolution", justify="center")
    table.add_column("Clipping Warning", justify="center")
    table.add_column("Saved File", style="dim")

    clipped_summary: Dict[str, List[str]] = {}

    for label, width, height in viewports:
        win32gui.MoveWindow(hwnd, 20, 20, width, height, True)
        time.sleep(0.4)

        img: Image.Image = win.capture_as_image()
        shot_path = output_dir / f"{label}.png"
        img.save(shot_path)

        win_rect = win.rectangle()
        clipped_controls = []
        for child in win.descendants():
            try:
                c_rect = child.rectangle()
                if c_rect.width() == 0 or c_rect.height() == 0:
                    continue
                if c_rect.right > win_rect.right + 2 or c_rect.bottom > win_rect.bottom + 2:
                    name = (
                        child.window_text()
                        or child.element_info.automation_id
                        or child.friendly_class_name()
                    )
                    clipped_controls.append(name)
            except Exception:
                continue

        if clipped_controls:
            unique_clipped = sorted(set(clipped_controls))
            clipped_summary[label] = unique_clipped
            clip_status = f"[bold red]{len(unique_clipped)} clipped[/bold red]"
        else:
            clip_status = "[green]None[/green]"

        if baseline_dir and (baseline_dir / f"{label}.png").exists():
            base_img = Image.open(baseline_dir / f"{label}.png").convert("RGB")
            curr_img = img.convert("RGB")
            if base_img.size == curr_img.size:
                diff = ImageChops.difference(base_img, curr_img)
                if diff.getbbox():
                    diff.save(output_dir / f"{label}_DIFF.png")
                    clip_status += " [yellow](Visual Diff!)[/yellow]"

        table.add_row(label, f"{width}x{height}", clip_status, str(shot_path))

    console.print(table)

    if clipped_summary:
        console.print("\n[bold yellow]Overflow / Clipped Control Details:[/bold yellow]")
        for profile, controls in clipped_summary.items():
            console.print(f"  • [cyan]{profile}[/cyan]: {', '.join(controls[:10])}")
            
    console.print(Panel.fit(f"Screenshots saved to [bold]{output_dir.resolve()}[/bold]", border_style="green"))
            
            

if __name__ == "__main__":
    app()