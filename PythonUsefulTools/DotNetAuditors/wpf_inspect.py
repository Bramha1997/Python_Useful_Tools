from pywinauto import Application
from rich.console import Console

console = Console()
exe_name = input("Enter WPF process name (e.g., MyWpfApp.exe): ").strip()
if not exe_name.lower().endswith(".exe"):
    exe_name += ".exe"

# Connect to running WPF app using UI Automation ('uia' backend is required for WPF)
app = Application(backend="uia").connect(path=exe_name)
main_win = app.top_window()

console.print(f"\n[bold cyan]Connected to window:[/bold cyan] {main_win.window_text()}\n")
console.print("[yellow]Available Buttons & Tabs:[/yellow]")

# Print clickable buttons and tab items
for ctrl in main_win.descendants():
    ctrl_type = ctrl.element_info.control_type
    name = ctrl.element_info.name
    auto_id = ctrl.element_info.automation_id
    
    if ctrl_type in ["Button", "TabItem"] and (name or auto_id):
        console.print(f"• [{ctrl_type}] Name: [green]'{name}'[/green] | AutomationId: [magenta]'{auto_id}'[/magenta]")
