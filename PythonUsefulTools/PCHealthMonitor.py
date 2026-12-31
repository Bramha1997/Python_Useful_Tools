import time
import psutil
import matplotlib.pyplot as plt
from rich.console import Console
from rich.table import Table

console = Console()
cpu_readings = []
ram_readings = []
timestamps = []

console.print("[bold cyan]Monitoring PC CPU & RAM for 10 seconds...[/bold cyan]\n")

# 1. Collect 10 readings (1 per second) using 'psutil'
for i in range(1, 11):
    cpu = psutil.cpu_percent(interval=1)
    ram = psutil.virtual_memory().percent
    
    cpu_readings.append(cpu)
    ram_readings.append(ram)
    timestamps.append(f"{i}s")
    console.print(f"Second {i:2d} -> CPU: [yellow]{cpu}%[/yellow] | RAM: [magenta]{ram}%[/magenta]")

# 2. Display summary table in CMD using 'rich'
disk = psutil.disk_usage("C:\\")
table = Table(title="\nSystem Resource Summary")
table.add_column("Metric", style="cyan")
table.add_column("Value", justify="right", style="green")

table.add_row("Average CPU Usage", f"{sum(cpu_readings)/len(cpu_readings):.1f}%")
table.add_row("Peak CPU Usage", f"{max(cpu_readings):.1f}%")
table.add_row("Current RAM Usage", f"{ram_readings[-1]:.1f}%")
table.add_row("C: Drive Free Space", f"{disk.free / (1024**3):.1f} GB")

console.print(table)

# 3. Plot performance graph using 'matplotlib'
plt.figure(figsize=(8, 4))
plt.plot(timestamps, cpu_readings, marker="o", label="CPU %", color="orange")
plt.plot(timestamps, ram_readings, marker="s", label="RAM %", color="blue")
plt.ylim(0, 100)
plt.title("PC CPU & RAM Usage (10 Seconds)")
plt.xlabel("Time")
plt.ylabel("Usage (%)")
plt.legend()
plt.grid(True, linestyle="--", alpha=0.5)
plt.tight_layout()
plt.savefig("pc_health.png")
plt.show()
