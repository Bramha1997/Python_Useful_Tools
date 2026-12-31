import time
import ctypes
import psutil
from rich.console import Console

console = Console()
user32 = ctypes.windll.user32

# Windows API constants for checking if a window's UI thread is responsive
SMTO_ABORTIFHUNG = 0x0002
WM_NULL = 0x0000

target_exe = input("Enter WPF process name (e.g., MyWpfApp.exe): ").strip()
if not target_exe.lower().endswith(".exe"):
    target_exe += ".exe"

# Find PID
target_pid = None
for p in psutil.process_iter(["pid", "name"]):
    if p.info["name"] and p.info["name"].lower() == target_exe.lower():
        target_pid = p.info["pid"]
        break

if not target_pid:
    console.print(f"[bold red]'{target_exe}' is not running.[/bold red]")
    exit()

# Find main window handle (HWND) for that PID
hwnd_found = []
def enum_windows_callback(hwnd, _):
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value == target_pid and user32.IsWindowVisible(hwnd):
        hwnd_found.append(hwnd)
    return True

WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
user32.EnumWindows(WNDENUMPROC(enum_windows_callback), 0)

if not hwnd_found:
    console.print("[bold red]Could not find a visible window for this process.[/bold red]")
    exit()

main_hwnd = hwnd_found[0]
console.print(f"[bold cyan]Checking UI responsiveness of '{target_exe}' for 60s...[/bold cyan]\n")

for sec in range(1, 61):
    start = time.perf_counter()
    result = ctypes.c_ulong()
    # Ping UI thread with a 200ms timeout
    responsive = user32.SendMessageTimeoutW(main_hwnd, WM_NULL, 0, 0, SMTO_ABORTIFHUNG, 200, ctypes.byref(result))
    latency_ms = (time.perf_counter() - start) * 1000

    if not responsive or latency_ms > 150:
        console.print(f"[{sec:2d}s] [bold red]UI FREEZE DETECTED! Response took {latency_ms:.0f} ms[/bold red]")
    else:
        console.print(f"[{sec:2d}s] UI Smooth ({latency_ms:.1f} ms)", style="green")
    time.sleep(1)
