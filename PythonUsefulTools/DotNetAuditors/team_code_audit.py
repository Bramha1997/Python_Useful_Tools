import os
import subprocess
import json
import pandas as pd
import lizard
from rich.console import Console
from rich.table import Table

console = Console()

repo_path = input("Enter path to your team's repository folder: ").strip().strip('"')

if not os.path.isdir(repo_path):
    console.print("[bold red]Invalid folder path.[/bold red]")
    exit()

console.print(f"\n[bold cyan]Running offline code quality analysis on:[/bold cyan] {repo_path}\n")

# 1. Analyze Cyclomatic Complexity & Function Size across C#, Python, JS, etc. using Lizard
function_metrics = []
file_summaries = []

for root, _, files in os.walk(repo_path):
    if any(skip in root.lower() for skip in ["\\bin", "\\obj", "\\.git", "\\node_modules", "\\venv"]):
        continue
    for file in files:
        if file.endswith((".cs", ".py", ".js", ".ts", ".cpp", ".java")):
            full_path = os.path.join(root, file)
            rel_path = os.path.relpath(full_path, repo_path)
            
            analysis = lizard.analyze_file(full_path)
            max_ccn = max([f.cyclomatic_complexity for f in analysis.function_list], default=0)
            
            file_summaries.append({
                "File": rel_path,
                "Lines_of_Code": analysis.nloc,
                "Function_Count": len(analysis.function_list),
                "Avg_Complexity": round(analysis.average_cyclomatic_complexity, 2),
                "Max_Complexity": max_ccn
            })
            
            for func in analysis.function_list:
                # Flag functions with Cyclomatic Complexity > 10 or length > 50 lines
                status = "OK"
                if func.cyclomatic_complexity > 15 or func.nloc > 80:
                    status = "CRITICAL - Refactor"
                elif func.cyclomatic_complexity > 10 or func.nloc > 50:
                    status = "WARNING - Complex"
                    
                function_metrics.append({
                    "File": rel_path,
                    "Function": func.name,
                    "Start_Line": func.start_line,
                    "Lines_of_Code": func.nloc,
                    "Cyclomatic_Complexity": func.cyclomatic_complexity,
                    "Parameters": len(func.parameters),
                    "Quality_Status": status
                })

df_files = pd.DataFrame(file_summaries)
df_funcs = pd.DataFrame(function_metrics)

if df_funcs.empty:
    console.print("[yellow]No supported source files (.cs, .py, .js, .ts) found.[/yellow]")
    exit()

# Sort worst offenders to the top
df_hotspots = df_funcs[df_funcs["Quality_Status"] != "OK"].sort_values(
    by="Cyclomatic_Complexity", ascending=False
)

# 2. Print Dev Lead Executive Summary in CMD
table = Table(title="Code Quality Executive Summary")
table.add_column("Metric", style="cyan")
table.add_column("Value", justify="right", style="green")

table.add_row("Total Files Scanned", str(len(df_files)))
table.add_row("Total Lines of Code (NLOC)", f"{df_files['Lines_of_Code'].sum():,}")
table.add_row("Total Functions / Methods", str(len(df_funcs)))
table.add_row("Complex Functions (CCN > 10)", f"[yellow]{len(df_hotspots)}[/yellow]")
table.add_row("Critical Hotspots (CCN > 15)", f"[red]{len(df_funcs[df_funcs['Cyclomatic_Complexity'] > 15])}[/red]")
console.print(table)

# Show Top 10 Hotspots in Terminal
if not df_hotspots.empty:
    hotspot_table = Table(title="\nTop 10 Refactoring Hotspots (Highest Complexity)")
    hotspot_table.add_column("File", style="cyan")
    hotspot_table.add_column("Method / Function", style="magenta")
    hotspot_table.add_column("CCN", justify="right", style="red")
    hotspot_table.add_column("Lines", justify="right", style="yellow")
    
    for _, row in df_hotspots.head(10).iterrows():
        hotspot_table.add_row(
            row["File"], row["Function"], str(row["Cyclomatic_Complexity"]), str(row["Lines_of_Code"])
        )
    console.print(hotspot_table)

# 3. Export Multi-Sheet Excel Report for Team Code Reviews
report_file = "Team_Code_Quality_Report.xlsx"
with pd.ExcelWriter(report_file, engine="openpyxl") as writer:
    df_hotspots.to_excel(writer, sheet_name="Refactoring_Hotspots", index=False)
    df_files.sort_values(by="Max_Complexity", ascending=False).to_excel(writer, sheet_name="File_Summary", index=False)
    df_funcs.to_excel(writer, sheet_name="All_Functions", index=False)

console.print(f"\n[bold green]Full audit report saved to '{report_file}'![/bold green]")
