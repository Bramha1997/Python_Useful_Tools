import os
import re
from rich.console import Console
from rich.table import Table

console = Console()
project_dir = input("Enter path to your WPF project folder: ").strip().strip('"')

issues = []

# Patterns that commonly cause slowness or leaks in WPF
rules = [
    (".xaml", r"<ScrollViewer[\s\S]*?<(DataGrid|ListView|ListBox)", "Virtualization Broken: List/DataGrid nested inside a ScrollViewer."),
    (".xaml", r"<SolidColorBrush(?![^>]*Freeze)", "Unfrozen Brush: Add po:Freeze='True' to static brushes to save memory."),
    (".cs", r"new\s+DispatcherTimer", "Potential Leak: Ensure DispatcherTimer.Stop() is called when view unloads."),
    (".cs", r"\+=\s*new\s+EventHandler|\+=\s*[a-zA-Z0-9_]+;", "Event Subscription: Verify matching '-=' exists to prevent memory leaks."),
    (".cs", r"\.Result\b|\.Wait\(\)", "UI Freeze Risk: Blocking async call (.Result/.Wait) can deadlock/freeze WPF UI thread.")
]

for root, _, files in os.walk(project_dir):
    if any(skip in root for skip in ["\\bin", "\\obj", "\\.git"]):
        continue
    for file in files:
        ext = os.path.splitext(file)[1].lower()
        filepath = os.path.join(root, file)
        
        if ext in [".xaml", ".cs"]:
            try:
                with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                for target_ext, pattern, message in rules:
                    if ext == target_ext and re.search(pattern, content):
                        issues.append((file, message))
            except Exception:
                continue

table = Table(title=f"WPF Code Audit Results ({len(issues)} warnings)")
table.add_column("File", style="cyan")
table.add_column("Potential Issue", style="yellow")

for file, msg in issues[:30]:  # Show top 30 findings
    table.add_row(file, msg)

console.print(table)
