import time
import psutil
import matplotlib.pyplot as plt
from rich.console import Console
from rich.table import Table

console = Console()

# Replace with your WPF app's exact process name (e.g., "MyWpfApp.exe")
TARGET_EXE = "WpfAppDemoWithVsc.exe"
DURATION_SECONDS = 60  # Monitor for 60 seconds (interact with your WPF app during this time)

def find_process(exe_name):
    for proc in psutil.process_iter(["pid", "name"]):
        if proc.info["name"] and proc.info["name"].lower() == exe_name.lower():
            return proc
    return None

proc = find_process(TARGET_EXE)

if not proc:
    console.print(f"[bold red]Could not find '{TARGET_EXE}'. Launch your WPF app first![/bold red]")
    exit()

console.print(f"[bold cyan]Tracking '{TARGET_EXE}' (PID: {proc.pid}) for {DURATION_SECONDS}s...[/bold cyan]")
console.print("[yellow]Tip: Open and close windows/views inside your WPF app repeatedly now.[/yellow]\n")

times, private_mb, gdi_handles, user_handles = [], [], [], []

for sec in range(1, DURATION_SECONDS + 1):
    try:
        # Private memory (vms/private) is the best external metric for .NET leaks
        mem_info = proc.memory_full_info()
        priv = mem_info.uss / (1024 * 1024)  # Unique Set Size (Private RAM in MB)
        gdi = proc.num_handles()             # Total OS handles
        
        times.append(sec)
        private_mb.append(priv)
        gdi_handles.append(gdi)
        
        if sec % 5 == 0:
            console.print(f"[{sec:2d}s] Private RAM: [green]{priv:.2f} MB[/green] | OS Handles: [magenta]{gdi}[/magenta]")
        time.sleep(1)
    except psutil.NoSuchProcess:
        console.print("[bold red]WPF app closed during monitoring.[/bold red]")
        break

# Analyze start vs. end memory
if len(private_mb) > 2:
    diff = private_mb[-1] - private_mb[0]
    table = Table(title=f"\nLeak Check Summary: {TARGET_EXE}")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", justify="right", style="green")
    
    table.add_row("Start Private RAM", f"{private_mb[0]:.2f} MB")
    table.add_row("End Private RAM", f"{private_mb[-1]:.2f} MB")
    table.add_row("Net Change", f"{diff:+.2f} MB")
    table.add_row("Start -> End Handles", f"{gdi_handles[0]} -> {gdi_handles[-1]}")
    console.print(table)

    # Plot memory trend
    plt.figure(figsize=(9, 4))
    plt.plot(times, private_mb, color="crimson", linewidth=2, label="Private RAM (MB)")
    plt.title(f"Memory Growth Trend - {TARGET_EXE}")
    plt.xlabel("Time (seconds)")
    plt.ylabel("Private Memory (MB)")
    plt.grid(True, linestyle="--", alpha=0.5)
    plt.legend()
    plt.tight_layout()
    plt.savefig("wpf_memory_trend.png")
    plt.show()
