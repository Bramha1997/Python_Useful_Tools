import os
import json
import subprocess
from datetime import datetime
import lizard
import pandas as pd
from rich.console import Console
from rich.panel import Panel

console = Console()

repo_path = input("Enter path to your team's Git repository folder: ").strip().strip('"')
if not os.path.isdir(repo_path):
    console.print("[bold red]Invalid repository path.[/bold red]")
    exit()

is_git_repo = os.path.isdir(os.path.join(repo_path, ".git"))
if not is_git_repo:
    console.print("[yellow]Warning: '.git' folder not found at root. Author attribution will show 'Unknown'.[/yellow]")

console.print(f"\n[bold cyan]Running Offline Sonar-Lite + Git Author Audit on:[/bold cyan] {repo_path}\n")

# Helper: Get last Git author & date for a specific file/line range (100% offline)
def get_git_attribution(rel_file_path, start_line, end_line):
    if not is_git_repo:
        return "Unknown", "N/A"
    try:
        cmd = [
            "git", "-C", repo_path, "log", "-n", "1",
            f"-L{start_line},{max(start_line, end_line)}:{rel_file_path}",
            "--format=%an|%ad", "--date=short"
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
        for line in res.stdout.splitlines():
            if "|" in line and not line.startswith(("diff ", "@@", "+", "-")):
                author, date_str = line.split("|", 1)
                return author.strip(), date_str.strip()
    except Exception:
        pass

    # Fallback to file-level last commit author
    try:
        cmd = ["git", "-C", repo_path, "log", "-n", "1", "--format=%an|%ad", "--date=short", "--", rel_file_path]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=2)
        if "|" in res.stdout:
            author, date_str = res.stdout.strip().split("|", 1)
            return author.strip(), date_str.strip()
    except Exception:
        pass
    return "Unknown", "N/A"

# ---------------------------------------------------------
# 1. COMPLEXITY & DUPLICATE CODE (Lizard)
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

        # Only run git blame/log on flagged hotspots to keep scan super fast
        if severity != "INFO":
            author, last_date = get_git_attribution(rel_path, fn.start_line, fn.end_line)
        else:
            author, last_date = "-", "-"

        func_rows.append({
            "File": rel_path,
            "Symbol": fn.name,
            "Line": fn.start_line,
            "NLOC": fn.nloc,
            "Complexity": fn.cyclomatic_complexity,
            "Severity": severity,
            "Last_Author": author,
            "Last_Modified": last_date,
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
                        uri = loc.get("artifactLocation", {}).get("uri", "Unknown")
                        line_no = loc.get("region", {}).get("startLine", 1)
                        author, last_date = get_git_attribution(uri, line_no, line_no)
                        roslyn_issues.append({
                            "Tool": "Roslyn (C#)",
                            "Rule": res.get("ruleId", "CS_WARN"),
                            "Severity": res.get("level", "warning").upper(),
                            "File": uri,
                            "Line": line_no,
                            "Last_Author": author,
                            "Message": res.get("message", {}).get("text", ""),
                            "Tech_Debt_Mins": 15
                        })
            except Exception:
                pass

# ---------------------------------------------------------
# 3. PYTHON SECURITY SCAN (Bandit, if installed)
# ---------------------------------------------------------
if any(f.endswith(".py") for f in source_files):
    try:
        bandit_res = subprocess.run(
            ["bandit", "-r", repo_path, "-f", "json", "-q"],
            capture_output=True, text=True
        )
        if bandit_res.stdout:
            b_data = json.loads(bandit_res.stdout)
            for item in b_data.get("results", []):
                rel_b_file = os.path.relpath(item.get("filename", ""), repo_path)
                line_no = item.get("line_number", 1)
                author, _ = get_git_attribution(rel_b_file, line_no, line_no)
                roslyn_issues.append({
                    "Tool": "Bandit (Security)",
                    "Rule": item.get("test_id", "B000"),
                    "Severity": item.get("issue_severity", "MEDIUM"),
                    "File": rel_b_file,
                    "Line": line_no,
                    "Last_Author": author,
                    "Message": item.get("issue_text", ""),
                    "Tech_Debt_Mins": 20
                })
    except FileNotFoundError:
        pass

df_issues = pd.DataFrame(roslyn_issues)

# ---------------------------------------------------------
# 4. TEAM AUTHOR SUMMARY (Hotspots & Commits per Dev)
# ---------------------------------------------------------
df_hotspots = df_funcs[df_funcs["Severity"] != "INFO"].copy() if not df_funcs.empty else pd.DataFrame()
author_summary_rows = []

if is_git_repo:
    try:
        shortlog = subprocess.run(
            ["git", "-C", repo_path, "shortlog", "-sn", "--no-merges", "HEAD"],
            capture_output=True, text=True
        ).stdout
        for line in shortlog.strip().splitlines():
            parts = line.strip().split("\t")
            if len(parts) == 2:
                commits, dev_name = int(parts[0]), parts[1].strip()
                dev_smells = len(df_hotspots[df_hotspots["Last_Author"] == dev_name]) if not df_hotspots.empty else 0
                dev_debt = round(df_hotspots[df_hotspots["Last_Author"] == dev_name]["Tech_Debt_Mins"].sum() / 60, 1) if not df_hotspots.empty else 0.0
                author_summary_rows.append({
                    "Developer": dev_name,
                    "Total_Commits": commits,
                    "Active_Hotspots": dev_smells,
                    "Hotspot_Debt_Hrs": dev_debt
                })
    except Exception:
        pass

df_authors = pd.DataFrame(author_summary_rows)

# ---------------------------------------------------------
# 5. QUALITY GATE & RATINGS
# ---------------------------------------------------------
code_smells = len(df_hotspots)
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
    title="Sonar-Lite Team Quality Report",
    expand=False
))

# ---------------------------------------------------------
# 6. EXPORT HTML DASHBOARD & EXCEL REPORT
# ---------------------------------------------------------
authors_html = (
    df_authors.to_html(index=False, classes="table")
    if not df_authors.empty else "<p>No Git commit history found.</p>"
)
hotspots_html = (
    df_hotspots.sort_values(by="Complexity", ascending=False).head(30).to_html(index=False, classes="table")
