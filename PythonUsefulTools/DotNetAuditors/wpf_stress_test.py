import time
import psutil
import matplotlib.pyplot as plt
from pywinauto import Application
from rich.console import Console

console = Console()

exe_name = input("Enter WPF process name (e.g., MyWpfApp.exe): ").strip()
if not exe_name.lower().endswith(".exe"):
    exe_name += ".exe"

control_name = input("Enter exact Button or Tab Name to click repeatedly: ").strip()
iterations = int(input("How many times to click? (e.g., 20): ").strip() or "20")

# 1. Attach both pywinauto (for clicking) and psutil (for memory tracking)
app = Application(backend="uia").connect(path=exe_name)
main_win = app.top_window()
proc = psutil.Process(app.process)

console.print(f"\n[bold cyan]Starting {iterations}-cycle stress test on '{control_name}'...[/bold cyan]\n")

cycles, memory_readings = [], []

# Record baseline memory before clicking
baseline_mb = proc.memory_full_info().uss / (1024 * 1024)
cycles.append(0)
memory_readings.append(baseline_mb)
console.print(f"Cycle  0 (Baseline) -> Private RAM: [green]{baseline_mb:.2f} MB[/green]")

# 2. Repeatedly click the target WPF control and measure RAM
for i in range(1, iterations + 1):
    try:
        # Find and click the button/tab by its Name
        target = main_win.child_window(title=control_name, found_index=0)
        target.click_input()
        
        # Give WPF UI & Garbage Collector a brief moment to settle
        time.sleep(0.8)
        
        current_mb = proc.memory_full_info().uss / (1024 * 1024)
        cycles.append(i)
        memory_readings.append(current_mb)
        console.print(f"Cycle {i:2d} -> Private RAM: [yellow]{current_mb:.2f} MB[/yellow]")
        
    except Exception as e:
        console.print(f"[bold red]Stopped at cycle {i}: {e}[/bold red]")
        break

# 3. Plot the stress-test memory curve
net_diff = memory_readings[-1] - baseline_mb
console.print(f"\n[bold]Net Memory Change after {len(cycles)-1} clicks:[/bold] {net_diff:+.2f} MB")

plt.figure(figsize=(9, 4))
plt.plot(cycles, memory_readings, marker="o", color="crimson", linewidth=2)
plt.title(f"WPF Stress Test: Clicking '{control_name}' ({len(cycles)-1}x)")
plt.xlabel("Click Cycle")
plt.ylabel("Private RAM (MB)")
plt.grid(True, linestyle="--", alpha=0.5)
plt.tight_layout()
plt.savefig("wpf_stress_test.png")
plt.show()
