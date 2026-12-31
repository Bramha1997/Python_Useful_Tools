import psutil
import pandas as pd
import matplotlib.pyplot as plt
from rich.console import Console
from rich.table import Table

console = Console()
console.print("[bold cyan]Scanning running Windows processes...[/bold cyan]\n")

# 1. Collect memory usage for all running processes using 'psutil'
process_list = []
for proc in psutil.process_iter(["name", "memory_info"]):
    try:
        name = proc.info["name"]
        mem_mb = proc.info["memory_info"].rss / (1024 * 1024)  # Convert bytes to MB
        process_list.append({"App": name, "RAM_MB": mem_mb})
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        continue

# 2. Group duplicate processes (e.g., multiple Chrome tabs) and sort top 10 with 'pandas'
df = pd.DataFrame(process_list)
top_apps = (
    df.groupby("App", as_index=False)["RAM_MB"]
    .sum()
    .sort_values(by="RAM_MB", ascending=False)
    .head(10)
)

# 3. Print a formatted table in CMD using 'rich'
table = Table(title="Top 10 RAM-Consuming Apps")
table.add_column("Rank", justify="center", style="yellow")
table.add_column("Application", style="cyan")
table.add_column("RAM Used (MB)", justify="right", style="green")

for rank, (_, row) in enumerate(top_apps.iterrows(), start=1):
    table.add_row(str(rank), row["App"], f"{row['RAM_MB']:.1f} MB")

console.print(table)

# 4. Plot a horizontal bar chart using 'matplotlib'
plt.figure(figsize=(9, 5))
# Reverse order so #1 app appears at the top of the bar chart
plot_df = top_apps.iloc[::-1]
plt.barh(plot_df["App"], plot_df["RAM_MB"], color="coral")
plt.xlabel("Memory Usage (MB)")
plt.title("Top 10 Memory-Consuming Processes on Your PC")
plt.grid(axis="x", linestyle="--", alpha=0.5)
plt.tight_layout()
plt.savefig("top_ram_apps.png")
plt.show()
