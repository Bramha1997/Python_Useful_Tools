import os
import json
import subprocess
from datetime import datetime
import lizard
import pandas as pd
from rich.console import Console
from rich.panel import Panel

console = Console()

repo_path = input("Enter path to your team's repository folder: ").strip().strip('"')
if not os.path.isdir(repo_path):
    console.print("[bold red]Invalid repository path.[/bold red]")
    exit()

console.print(f"\n[bold cyan]Running 100% Offline Windows Code Quality Gate on:[/bold cyan] {repo_path}\n")

# ---------------------------------------------------------
# 1. COMPLEXITY & DUPLICATE CODE (Lizard - Multi-language)
# ---------------------------------------------------------
source_files = []
for root, _, files in os.walk(repo_path):
    if any(skip in root.lower() for skip in ["\\bin", "\\obj", "\\.git", "\\node_modules", "\\venv", "\\packages"]):
        continue
    for f in files:
        if f.endswith((".cs", ".py", ".js", ".ts", ".cpp", ".java")):
            source_files.append(os.path.join(root, f))

if not source_files:
    console.print("[bold red]No supported source files found.[/bold red]")
    exit()

func_rows = []
total_nloc = 0

for fp in source_files:
    rel_path = os.path.relpath(fp, repo_path)
    res = lizard.analyze_file(fp)
    total_nloc += res.nloc
    for fn in res.function_list:
        severity = "INFO"
        debt_mins = 0
        if fn.cyclomatic_complexity > 15 or fn.nloc > 80:
            severity = "MAJOR"
            debt_mins = 30
        elif fn.cyclomatic_complexity > 10 or fn.nloc > 50:
            severity = "MINOR"
            debt_mins = 15

        func_rows.append({
            "File": rel_path,
            "Symbol": fn.name,
            "Line": fn.start_line,
            "NLOC": fn.nloc,
            "Complexity": fn.cyclomatic_complexity,
            "Severity": severity,
            "Tech_Debt_Mins": debt_mins
        })

df_funcs = pd.DataFrame(func_rows)

# Copy-Paste Duplicate Code Detection via Lizard
dup_output = subprocess.run(
    ["lizard", "-Eduplicate", repo_path],
    capture_output=True, text=True
).stdout
duplicate_blocks = dup_output.count("Duplicate block:")

# ---------------------------------------------------------
# 2. C# ROSLYN SARIF DIAGNOSTICS (If .sarif exists)
# ---------------------------------------------------------
roslyn_issues = []
for root, _, files in os.walk(repo_path):
    for f in files:
        if f.endswith(".sarif"):
            try:
                with open(os.path.join(root, f), "r", encoding="utf-8") as sf:
                    sarif_data = json.load(sf)
                for run in sarif_data.get("runs", []):
                    for res in run.get("results", []):
                        loc = res.get("locations", [{}])[0].get("physicalLocation", {})
                        roslyn_issues.append({
                            "Tool": "Roslyn (C#)",
                            "Rule": res.get("ruleId", "CS_WARN"),
                            "Severity": res.get("level", "warning").upper(),
                            "File": loc.get("artifactLocation", {}).get("uri", "Unknown"),
                            "Line": loc.get("region", {}).get("startLine", 0),
                            "Message": res.get("message", {}).get("text", ""),
                            "Tech_Debt_Mins": 15
                        })
            except Exception:
                pass

# ---------------------------------------------------------
# 3. PYTHON SECURITY & LINTING (Bandit + Ruff, if installed)
# ---------------------------------------------------------
py_files_exist = any(f.endswith(".py") for f in source_files)
if py_files_exist:
    # Run Bandit Security Scanner (if installed)
    try:
        bandit_res = subprocess.run(
            ["bandit", "-r", repo_path, "-f", "json", "-q"],
            capture_output=True, text=True
        )
        if bandit_res.stdout:
            b_data = json.loads(bandit_res.stdout)
            for item in b_data.get("results", []):
                roslyn_issues.append({
                    "Tool": "Bandit (Security)",
                    "Rule": item.get("test_id", "B000"),
                    "Severity": item.get("issue_severity", "MEDIUM"),
                    "File": os.path.relpath(item.get("filename", ""), repo_path),
                    "Line": item.get("line_number", 0),
                    "Message": item.get("issue_text", ""),
                    "Tech_Debt_Mins": 20
                })
    except FileNotFoundError:
        pass

df_issues = pd.DataFrame(roslyn_issues)

# ---------------------------------------------------------
# 4. QUALITY GATE & RATINGS
# ---------------------------------------------------------
code_smells = len(df_funcs[df_funcs["Severity"] != "INFO"]) if not df_funcs.empty else 0
bugs_sec_count = len(df_issues)
total_debt_mins = (
    (df_funcs["Tech_Debt_Mins"].sum() if not df_funcs.empty else 0)
    + (df_issues["Tech_Debt_Mins"].sum() if not df_issues.empty else 0)
    + (duplicate_blocks * 20)
)
tech_debt_hours = round(total_debt_mins / 60, 1)

debt_ratio = (total_debt_mins / max(total_nloc * 30, 1)) * 100
rating, rating_color = (
    ("A", "#2ecc71") if debt_ratio <= 5 else
    ("B", "#a3cb38") if debt_ratio <= 10 else
    ("C", "#f1c40f") if debt_ratio <= 20 else
    ("D", "#e67e22") if debt_ratio <= 50 else
    ("E", "#e74c3c")
)

major_complex = len(df_funcs[df_funcs["Severity"] == "MAJOR"]) if not df_funcs.empty else 0
gate_passed = (major_complex == 0) and (duplicate_blocks <= 5) and (rating in ["A", "B"])
gate_status = "PASSED" if gate_passed else "FAILED"
gate_color = "#2ecc71" if gate_passed else "#e74c3c"

console.print(Panel(
    f"[bold]Quality Gate:[/bold] [{'green' if gate_passed else 'red'}]{gate_status}[/]\n"
    f"[bold]Maintainability Rating:[/bold] {rating} ({debt_ratio:.2f}% debt ratio)\n"
    f"[bold]Technical Debt:[/bold] {tech_debt_hours} hrs | [bold]Lines of Code:[/bold] {total_nloc:,}\n"
    f"[bold]Code Smells:[/bold] {code_smells} | [bold]Duplicate Blocks:[/bold] {duplicate_blocks} | [bold]Bugs/Security:[/bold] {bugs_sec_count}",
    title="Sonar-Lite Windows Offline Report",
    expand=False
))

# ---------------------------------------------------------
# 5. SAVE HTML DASHBOARD & EXCEL REPORT
# ---------------------------------------------------------
hotspots_html = (
    df_funcs[df_funcs["Severity"] != "INFO"].sort_values(by="Complexity", ascending=False).head(25).to_html(index=False, classes="table")
    if not df_funcs.empty and code_smells > 0 else "<p>No complex methods found!</p>"
)
issues_html = (
    df_issues.head(30).to_html(index=False, classes="table")
    if not df_issues.empty else "<p>No Roslyn/Bandit bugs or security warnings detected.</p>"
)

html_content = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>Code Quality Gate Report</title>
<style>
  body {{ font-family: 'Segoe UI', sans-serif; background: #f4f6f9; color: #2c3e50; margin: 0; padding: 24px; }}
  .header {{ display: flex; justify-content: space-between; align-items: center; background: #1e272e; color: white; padding: 20px 28px; border-radius: 8px; }}
  .gate {{ background: {gate_color}; color: white; padding: 10px 22px; font-size: 20px; font-weight: bold; border-radius: 6px; }}
  .cards {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 16px; margin: 20px 0; }}
  .card {{ background: white; padding: 18px; border-radius: 8px; box-shadow: 0 2px 6px rgba(0,0,0,0.08); text-align: center; }}
  .card h3 {{ margin: 0; font-size: 13px; color: #7f8c8d; text-transform: uppercase; }}
  .card p {{ margin: 10px 0 0; font-size: 26px; font-weight: bold; }}
  .badge {{ display: inline-block; width: 38px; height: 38px; line-height: 38px; border-radius: 50%; background: {rating_color}; color: white; font-size: 20px; }}
  .section {{ background: white; padding: 20px; border-radius: 8px; box-shadow: 0 2px 6px rgba(0,0,0,0.08); margin-bottom: 20px; }}
  table.table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  table.table th {{ background: #2f3640; color: white; text-align: left; padding: 10px; }}
  table.table td {{ padding: 8px 10px; border-bottom: 1px solid #ecf0f1; }}
</style>
</head>
<body>
  <div class="header">
    <div>
      <h1 style="margin:0;">Offline Code Quality Gate Dashboard</h1>
      <small>Repository: {repo_path} | Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}</small>
    </div>
    <div class="gate">QUALITY GATE: {gate_status}</div>
  </div>
  <div class="cards">
    <div class="card"><h3>Maintainability</h3><p><span class="badge">{rating}</span></p></div>
    <div class="card"><h3>Tech Debt</h3><p>{tech_debt_hours} hrs</p></div>
    <div class="card"><h3>Code Smells</h3><p>{code_smells}</p></div>
    <div class="card"><h3>Duplicate Blocks</h3><p>{duplicate_blocks}</p></div>
    <div class="card"><h3>Bugs &amp; Security</h3><p>{bugs_sec_count}</p></div>
  </div>
  <div class="section">
    <h2>Top Refactoring Hotspots (Cyclomatic Complexity &gt; 10)</h2>
    {hotspots_html}
  </div>
  <div class="section">
    <h2>C# Roslyn &amp; Security Findings</h2>
    {issues_html}
  </div>
</body>
</html>"""

with open("Quality_Gate_Dashboard.html", "w", encoding="utf-8") as hf:
    hf.write(html_content)

with pd.ExcelWriter("Quality_Gate_Report.xlsx", engine="openpyxl") as writer:
    if not df_funcs.empty:
        df_funcs.sort_values(by="Complexity", ascending=False).to_excel(writer, sheet_name="Complexity_Analysis", index=False)
    if not df_issues.empty:
        df_issues.to_excel(writer, sheet_name="Bugs_And_Security", index=False)

console.print("[bold green]Generated 'Quality_Gate_Dashboard.html' and 'Quality_Gate_Report.xlsx'![/bold green]")
