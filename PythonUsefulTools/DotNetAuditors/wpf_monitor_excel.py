import time
from datetime import datetime
import psutil
import pandas as pd
import matplotlib.pyplot as plt
from rich.console import Console
from rich.table import Table

console = Console()

# 1. Ask for the WPF executable name in CMD
target_exe = input("Enter WPF process name (e.g., MyWpfApp.exe): ").strip()
if not target_exe.lower().endswith(".exe"):
    target_exe += ".exe"

duration = int(input("Monitor duration in seconds (e.g., 60): ").strip() or "60")

# 2. Find the running process
proc = None
for p in psutil.process_iter(["pid", "name"]):
    if p.info["name"] and p.info["name"].lower() == target_exe.lower():
        proc = p
        break

if not proc:
    console.print(f"[bold red]Error: '{target_exe}' is not currently running.[/bold red]")
    exit()

console.print(f"\n[bold cyan]Monitoring '{target_exe}' (PID: {proc.pid}) for {duration}s...[/bold cyan]")
console.print("[yellow]Action: Open and close views/windows in your WPF app repeatedly now.[/yellow]\n")

records = []

# 3. Record Private Memory, Working Set, and OS Handles every second
for sec in range(1, duration + 1):
    try:
        mem = proc.memory_full_info()
        private_mb = mem.uss / (1024 * 1024)       # Private/Unique memory (best leak indicator)
        working_set_mb = mem.rss / (1024 * 1024)   # Total RAM in Working Set
        handles = proc.num_handles()               # Windows OS handles
        
        records.append({
            "Timestamp": datetime.now().strftime("%H:%M:%S"),
            "Second": sec,
            "Private_RAM_MB": round(private_mb, 2),
            "Working_Set_MB": round(working_set_mb, 2),
            "OS_Handles": handles
        })
        
        if sec % 5 == 0:
            console.print(
                f"[{sec:3d}s] Private RAM: [green]{private_mb:.2f} MB[/green] | "
                f"Working Set: [cyan]{working_set_mb:.2f} MB[/cyan] | "
                f"Handles: [magenta]{handles}[/magenta]"
            )
        time.sleep(1)
    except psutil.NoSuchProcess:
        console.print("[bold red]Process exited early.[/bold red]")
        break

# 4. Export log to Excel & generate leak trend chart
if len(records) > 2:
    df = pd.DataFrame(records)
    excel_file = f"{target_exe.replace('.exe', '')}_memory_log.xlsx"
    df.to_excel(excel_file, index=False)

    net_change = df["Private_RAM_MB"].iloc[-1] - df["Private_RAM_MB"].iloc[0]

    table = Table(title=f"\nSummary: {target_exe}")
    table.add_column("Metric", style="cyan")
    table.add_column("Result", justify="right", style="green")
    table.add_row("Start Private RAM", f"{df['Private_RAM_MB'].iloc[0]:.2f} MB")
    table.add_row("End Private RAM", f"{df['Private_RAM_MB'].iloc[-1]:.2f} MB")
    table.add_row("Net Memory Change", f"{net_change:+.2f} MB")
    table.add_row("Excel Report Saved", excel_file)
    console.print(table)

    # Plot graph
    plt.figure(figsize=(10, 5))
    plt.plot(df["Second"], df["Private_RAM_MB"], label="Private RAM (MB)", color="crimson", linewidth=2)
    plt.plot(df["Second"], df["Working_Set_MB"], label="Working Set (MB)", color="royalblue", linestyle="--")
    plt.title(f"WPF Memory Profile: {target_exe}")
    plt.xlabel("Time (Seconds)")
    plt.ylabel("Memory (MB)")
    plt.legend()
    plt.grid(True, alpha=0.4)
    plt.tight_layout()
    plt.savefig("wpf_leak_chart.png")
    plt.show()
