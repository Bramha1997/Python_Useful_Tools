import os
os.environ["GIT_PYTHON_REFRESH"] = "quiet"  # Prevent GitPython crash if git.exe is missing

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List
import typer
import lizard
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from pydantic import BaseModel
from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.progress import track
import tree_sitter_c_sharp as tscsharp
from tree_sitter import Language, Parser

try:
    from git import Repo
    GIT_AVAILABLE = True
except ImportError:
    GIT_AVAILABLE = False

app = typer.Typer(help="Offline WPF (.NET) Architecture, Security, Config & Code Quality Auditor")
console = Console()

# Initialize Tree-sitter C# Parser
CS_LANGUAGE = Language(tscsharp.language())
parser = Parser(CS_LANGUAGE)


# --- Data Models ---
class WPFFinding(BaseModel):
    file: str
    line: int
    layer: str     # "ViewModel", "Code-Behind", "Service / Data", "C# Core", "XAML UI", "Project/Config"
    category: str  # "Deadlock/Async", "MVVM Violation", "Memory Leak", "Security", "Complexity", "XAML", "Config/Deps"
    severity: str  # "HIGH", "MEDIUM", "LOW"
    message: str


# --- 1. Git Repository Health ---
def analyze_git_history(repo_path: Path) -> dict:
    if not GIT_AVAILABLE:
        return {"branch": "Local Folder (Git not in PATH)", "recent_commits": 0, "active_authors": 0}
    try:
        repo = Repo(repo_path)
        commits = list(repo.iter_commits(max_count=100))
        return {
            "branch": repo.active_branch.name,
            "recent_commits": len(commits),
            "active_authors": len({c.author.name for c in commits}),
        }
    except Exception:
        return {"branch": "Local Folder (No Git Repo)", "recent_commits": 0, "active_authors": 0}


# --- 2. Classify WPF Architectural Role ---
def classify_csharp_role(file_path: Path) -> str:
    name_lower = file_path.name.lower()
    if "viewmodel" in name_lower:
        return "ViewModel"
    if file_path.name.endswith(".xaml.cs"):
        return "Code-Behind"
    if any(k in name_lower for k in ["service", "repository", "db", "storage", "data", "helper"]):
        return "Service / Data"
    if any(k in name_lower for k in ["model", "entity", "item", "dto"]):
        return "Model"
    return "C# Core"


# --- 3. C# WPF / MVVM / Data / Async AST Scanner ---
def scan_wpf_csharp(file_path: Path) -> List[WPFFinding]:
    findings = []
    source_bytes = file_path.read_bytes()
    source_text = source_bytes.decode("utf-8", errors="ignore")
    tree = parser.parse(source_bytes)

    role = classify_csharp_role(file_path)
    is_viewmodel = role == "ViewModel"
    is_codebehind = role == "Code-Behind"

    # Rule A: Event Subscription Leak Check (+= vs -=)
    subscribes = len(re.findall(r"\+=\s*(?:new\s+\w+\s*\()?[\w\.]+", source_text))
    unsubscribes = len(re.findall(r"-=", source_text))
    if subscribes > unsubscribes:
        findings.append(
            WPFFinding(
                file=file_path.name,
                line=1,
                layer=role,
                category="Memory Leak",
                severity="MEDIUM",
                message=f"Found {subscribes} event subscription(s) (+=) vs {unsubscribes} unsubscription(s) (-=).",
            )
        )

    # Rule B: Native OS Process Handle Leak Check
    if "Process.GetProcesses" in source_text and "using " not in source_text and ".Dispose()" not in source_text:
        findings.append(
            WPFFinding(
                file=file_path.name,
                line=1,
                layer=role,
                category="Resource Leak",
                severity="HIGH",
                message="Process.GetProcesses() allocates native OS handles; dispose each Process to prevent leaks.",
            )
        )

    # Walk Tree-sitter AST
    cursor = tree.walk()
    visited_children = False
    while True:
        if not visited_children:
            node = cursor.node
            node_text = source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="ignore")
            line_num = node.start_point[0] + 1

            # Rule 1: Blocking Calls (.Wait(), Thread.Sleep())
            if node.type == "invocation_expression":
                if any(b in node_text for b in [".Wait(", "Thread.Sleep("]):
                    findings.append(
                        WPFFinding(
                            file=file_path.name,
                            line=line_num,
                            layer=role,
                            category="Deadlock/Async",
                            severity="HIGH",
                            message=f"Blocking call '{node_text.splitlines()[0][:50]}' freezes the WPF UI thread.",
                        )
                    )

                # Unsafe Process.Start
                if "Process.Start(" in node_text and "UseShellExecute" not in source_text:
                    findings.append(
                        WPFFinding(
                            file=file_path.name,
                            line=line_num,
                            layer=role,
                            category="Security",
                            severity="MEDIUM",
                            message="Process.Start() called without explicit ProcessStartInfo / UseShellExecute setting.",
                        )
                    )

                # Cross-thread ObservableCollection mutation inside Task.Run
                if "Task.Run" in node_text and any(m in node_text for m in [".Add(", ".Remove(", ".Clear("]):
                    if "Dispatcher" not in node_text and "EnableCollectionSynchronization" not in source_text:
                        findings.append(
                            WPFFinding(
                                file=file_path.name,
                                line=line_num,
                                layer=role,
                                category="Deadlock/Async",
                                severity="HIGH",
                                message="Collection modified inside Task.Run without Dispatcher; throws NotSupportedException in WPF.",
                            )
                        )

                # Magic strings in PropertyChanged("...")
                if "PropertyChanged" in node_text and '"' in node_text and "nameof(" not in node_text:
                    findings.append(
                        WPFFinding(
                            file=file_path.name,
                            line=line_num,
                            layer=role,
                            category="MVVM Smell",
                            severity="LOW",
                            message="Magic string in PropertyChanged; prefer nameof(...) or [CallerMemberName].",
                        )
                    )

            # Rule 2: Synchronous .Result access
            if node.type == "member_access_expression" and node_text.endswith(".Result"):
                findings.append(
                    WPFFinding(
                        file=file_path.name,
                        line=line_num,
                        layer=role,
                        category="Deadlock/Async",
                        severity="HIGH",
                        message=f"Synchronous '.Result' access on '{node_text}' risks WPF UI thread deadlock.",
                    )
                )

            # Rule 3: async void outside Code-Behind
            if node.type == "method_declaration":
                header = node_text.split("{")[0]
                if "async" in header and "void" in header and not is_codebehind:
                    findings.append(
                        WPFFinding(
                            file=file_path.name,
                            line=line_num,
                            layer=role,
                            category="Deadlock/Async",
                            severity="HIGH",
                            message="Avoid 'async void' in ViewModels/Services; unhandled exceptions crash the WPF process.",
                        )
                    )

            # Rule 4: Empty Catch Blocks
            if node.type == "catch_clause":
                body = node.child_by_field_name("body")
                if body and len(body.named_children) == 0:
                    findings.append(
                        WPFFinding(
                            file=file_path.name,
                            line=line_num,
                            layer=role,
                            category="Code Smell",
                            severity="MEDIUM",
                            message="Empty catch block silently swallows exceptions.",
                        )
                    )

            # Rule 5: MVVM Violations in ViewModels
            if is_viewmodel and node.type == "identifier":
                if node_text in {"MessageBox", "Window", "UserControl", "Application"}:
                    findings.append(
                        WPFFinding(
                            file=file_path.name,
                            line=line_num,
                            layer=role,
                            category="MVVM Violation",
                            severity="MEDIUM",
                            message=f"Direct UI type '{node_text}' referenced inside a ViewModel.",
                        )
                    )

            # Rule 6: Unsafe Deserializers
            if node.type == "identifier" and node_text in {"XamlReader", "BinaryFormatter"}:
                findings.append(
                    WPFFinding(
                        file=file_path.name,
                        line=line_num,
                        layer=role,
                        category="Security",
                        severity="HIGH",
                        message=f"Unsafe deserializer '{node_text}' detected (Arbitrary Code Execution / XAML Injection risk).",
                    )
                )

            # Rule 7: SQL Injection via Interpolated Strings ($"SELECT ... {var}")
            if node.type == "interpolated_string_expression":
                upper_sql = node_text.upper()
                if any(kw in upper_sql for kw in ["SELECT ", "INSERT INTO ", "UPDATE ", "DELETE FROM "]) and "{" in node_text:
                    findings.append(
                        WPFFinding(
                            file=file_path.name,
                            line=line_num,
                            layer=role,
                            category="Security",
                            severity="HIGH",
                            message="Potential SQL Injection: interpolated variable inside raw SQL query. Use parameterized queries.",
                        )
                    )

            # Rule 8: Hardcoded Secrets / Connection Strings
            if node.type == "variable_declarator":
                lower_text = node_text.lower()
                if any(k in lower_text for k in ["password", "connectionstring", "apikey", "secret"]) and "=" in lower_text:
                    if '"' in node_text and '""' not in node_text:
                        findings.append(
                            WPFFinding(
                                file=file_path.name,
                                line=line_num,
                                layer=role,
                                category="Security",
                                severity="HIGH",
                                message="Hardcoded credential/connection string in client binary (easily decompiled via ILSpy).",
                            )
                        )

        if not visited_children and cursor.goto_first_child():
            visited_children = False
        elif cursor.goto_next_sibling():
            visited_children = False
        elif cursor.goto_parent():
            visited_children = True
        else:
            break

    return findings


# --- 4. XAML Static Analyzer ---
def scan_wpf_xaml(file_path: Path) -> List[WPFFinding]:
    findings = []
    try:
        content = file_path.read_text(encoding="utf-8", errors="ignore")
        lines = content.splitlines()

        for idx, line in enumerate(lines, start=1):
            if "{Binding}" in line or "{Binding }" in line:
                findings.append(
                    WPFFinding(
                        file=file_path.name,
                        line=idx,
                        layer="XAML UI",
                        category="XAML",
                        severity="LOW",
                        message="Empty '{Binding}' relies implicitly on entire DataContext; specify an explicit Path.",
                    )
                )

            if any(tag in line for tag in ["<Grid", "<StackPanel", "<Border"]) and (
                'Width="' in line or 'Height="' in line
            ):
                findings.append(
                    WPFFinding(
                        file=file_path.name,
                        line=idx,
                        layer="XAML UI",
                        category="XAML",
                        severity="LOW",
                        message="Hardcoded Width/Height on layout container may break High-DPI scaling.",
                    )
                )

        ET.fromstring(content)
    except ET.ParseError as e:
        findings.append(
            WPFFinding(
                file=file_path.name,
                line=e.position[0] if hasattr(e, "position") else 1,
                layer="XAML UI",
                category="XAML",
                severity="HIGH",
                message=f"Malformed XAML XML structure: {e}",
            )
        )
    return findings


# --- 5. .csproj & App.config XML Auditor ---
def scan_csproj_and_config(file_path: Path) -> List[WPFFinding]:
    findings = []
    try:
        content = file_path.read_text(encoding="utf-8", errors="ignore")
        root = ET.fromstring(content)

        # Strip XML namespaces for clean tag matching
        for elem in root.iter():
            if "}" in elem.tag:
                elem.tag = elem.tag.split("}", 1)[1]

        # A. Audit .csproj files
        if file_path.suffix.lower() == ".csproj":
            outdated_tfms = {
                "net40", "net45", "net451", "net452", "net46", "net461", "net462", "net47", "net471", "net472",
                "v4.0", "v4.5", "v4.6", "v4.7", "netcoreapp3.0", "netcoreapp3.1", "net5.0", "net6.0", "net7.0"
            }
            risky_packages = {
                "Newtonsoft.Json": ("13.0.1", "Versions below 13.0.1 are vulnerable to DoS (CVE-2024-21907)."),
                "System.Text.Json": ("8.0.5", "Older versions may have known serialization DoS advisories."),
                "System.Data.SqlClient": ("4.8.6", "Legacy SQL client; migrate to Microsoft.Data.SqlClient."),
                "BinaryFormatter": ("0.0.0", "Unsafe deserialization library; strictly avoid."),
                "RestSharp": ("106.12.0", "Older RestSharp versions contain CRLF injection / security flaws."),
            }

            for tfm_tag in ["TargetFramework", "TargetFrameworks", "TargetFrameworkVersion"]:
                for node in root.findall(f".//{tfm_tag}"):
                    val = (node.text or "").strip().lower()
                    if any(old in val for old in outdated_tfms):
                        findings.append(
                            WPFFinding(
                                file=file_path.name,
                                line=1,
                                layer="Project/Config",
                                category="Config/Deps",
                                severity="MEDIUM",
                                message=f"Outdated or EOL Target Framework '{node.text}' detected; consider upgrading to .NET 8/9/10 LTS.",
                            )
                        )

            for pkg in root.findall(".//PackageReference"):
                pkg_name = pkg.attrib.get("Include", "")
                pkg_ver = pkg.attrib.get("Version", "")
                if pkg_name in risky_packages:
                    min_safe, note = risky_packages[pkg_name]
                    if pkg_ver and pkg_ver < min_safe:
                        findings.append(
                            WPFFinding(
                                file=file_path.name,
                                line=1,
                                layer="Project/Config",
                                category="Security",
                                severity="HIGH",
                                message=f"Risky NuGet package '{pkg_name}' v{pkg_ver}: {note}",
                            )
                        )
                if "*" in pkg_ver:
                    findings.append(
                        WPFFinding(
                            file=file_path.name,
                            line=1,
                            layer="Project/Config",
                            category="Config/Deps",
                            severity="MEDIUM",
                            message=f"Floating wildcard version '{pkg_ver}' on NuGet package '{pkg_name}' breaks reproducible builds.",
                        )
                    )

            # Check if Nullable reference types are disabled
            nullable_nodes = root.findall(".//Nullable")
            if not nullable_nodes or (nullable_nodes[0].text or "").strip().lower() != "enable":
                findings.append(
                    WPFFinding(
                        file=file_path.name,
                        line=1,
                        layer="Project/Config",
                        category="Config/Deps",
                        severity="LOW",
                        message="C# Nullable reference types (<Nullable>enable</Nullable>) not enabled; increases NullReferenceException risk.",
                    )
                )

        # B. Audit App.config / Web.config files
        elif file_path.name.lower() in {"app.config", "web.config"}:
            # Check unencrypted connectionStrings
            for conn_sec in root.findall(".//connectionStrings"):
                if "configProtectionProvider" not in conn_sec.attrib:
                    for add_node in conn_sec.findall("./add"):
                        conn_str = add_node.attrib.get("connectionString", "")
                        if any(k in conn_str.lower() for k in ["password=", "pwd=", "secret=", "accountkey="]):
                            findings.append(
                                WPFFinding(
                                    file=file_path.name,
                                    line=1,
                                    layer="Project/Config",
                                    category="Security",
                                    severity="HIGH",
                                    message=f"Plaintext credential in unencrypted <connectionStrings> ('{add_node.attrib.get('name', 'unnamed')}'). Use DPAPI/ProtectedConfiguration.",
                                )
                            )

            # Check sensitive appSettings keys
            for app_add in root.findall(".//appSettings/add"):
                key = app_add.attrib.get("key", "")
                val = app_add.attrib.get("value", "")
                if any(s in key.lower() for s in ["password", "secret", "apikey", "token", "privatekey"]) and val:
                    findings.append(
                        WPFFinding(
                            file=file_path.name,
                            line=1,
                            layer="Project/Config",
                            category="Security",
                            severity="HIGH",
                            message=f"Sensitive key '{key}' stored in plaintext inside {file_path.name}.",
                        )
                    )

            # Check insecure TLS/SSL overrides
            if "ServicePointManager" in content or "SecurityProtocol" in content:
                if "Tls11" in content or "Ssl3" in content:
                    findings.append(
                        WPFFinding(
                            file=file_path.name,
                            line=1,
                            layer="Project/Config",
                            category="Security",
                            severity="HIGH",
                            message="Legacy SSLv3/TLS 1.1 protocol enabled in configuration.",
                        )
                    )

    except ET.ParseError as e:
        findings.append(
            WPFFinding(
                file=file_path.name,
                line=e.position[0] if hasattr(e, "position") else 1,
                layer="Project/Config",
                category="Config/Deps",
                severity="HIGH",
                message=f"Malformed XML in {file_path.name}: {e}",
            )
        )
    return findings


# --- 6. Cyclomatic Complexity & File Metrics ---
def scan_complexity(file_path: Path, max_ccn: int) -> List[WPFFinding]:
    findings = []
    role = classify_csharp_role(file_path)
    analysis = lizard.analyze_file(str(file_path))
    for func in analysis.function_list:
        if func.cyclomatic_complexity > max_ccn:
            findings.append(
                WPFFinding(
                    file=file_path.name,
                    line=func.start_line,
                    layer=role,
                    category="Complexity",
                    severity="HIGH" if func.cyclomatic_complexity > max_ccn * 1.5 else "MEDIUM",
                    message=f"Method '{func.name}' has Cyclomatic Complexity {func.cyclomatic_complexity} (Max: {max_ccn}).",
                )
            )
    return findings


def build_csharp_metrics(cs_files: List[Path], target_console: Console) -> pd.DataFrame:
    rows = []
    metrics_table = Table(title="C# Codebase Architecture & Complexity Breakdown")
    metrics_table.add_column("File", style="cyan")
    metrics_table.add_column("Role", style="blue")
    metrics_table.add_column("NLOC", justify="right")
    metrics_table.add_column("Methods", justify="right")
    metrics_table.add_column("Max CCN", justify="right", style="bold")
    metrics_table.add_column("Avg CCN", justify="right")

    total_nloc = 0
    total_methods = 0

    for f in sorted(cs_files, key=lambda x: x.name):
        analysis = lizard.analyze_file(str(f))
        nloc = analysis.nloc
        funcs = analysis.function_list
        method_count = len(funcs)
        max_c = max((fn.cyclomatic_complexity for fn in funcs), default=0)
        avg_c = round(sum(fn.cyclomatic_complexity for fn in funcs) / method_count, 1) if method_count else 0.0
        role = classify_csharp_role(f)

        total_nloc += nloc
        total_methods += method_count
        rows.append({"File": f.name, "Role": role, "NLOC": nloc, "Methods": method_count, "Max_CCN": max_c, "Avg_CCN": avg_c})

        ccn_color = "red" if max_c >= 10 else ("yellow" if max_c >= 6 else "green")
        metrics_table.add_row(
            f.name,
            role,
            str(nloc),
            str(method_count),
            f"[{ccn_color}]{max_c}[/{ccn_color}]",
            str(avg_c),
        )

    metrics_table.add_section()
    metrics_table.add_row(
        "[bold]TOTAL[/bold]",
        f"[bold]{len(cs_files)} Files[/bold]",
        f"[bold]{total_nloc}[/bold]",
        f"[bold]{total_methods}[/bold]",
        "-",
        "-",
    )
    target_console.print(metrics_table)
    return pd.DataFrame(rows)


# --- 7. Offline Interactive Plotly Dashboard Generator ---
def generate_plotly_dashboard(
    repo_path: Path,
    metrics_df: pd.DataFrame,
    findings_df: pd.DataFrame,
    output_path: str = "wpf_interactive_dashboard.html",
):
    fig = make_subplots(
        rows=2,
        cols=2,
        subplot_titles=(
            "File Size (NLOC) vs. Max Cyclomatic Complexity",
            "Findings by Severity",
            "Findings by Category",
            "Code Volume (NLOC) by Architectural Role",
        ),
        specs=[[{"type": "scatter"}, {"type": "pie"}], [{"type": "bar"}, {"type": "bar"}]],
    )

    # Chart 1: Scatter plot (NLOC vs Max CCN)
    if not metrics_df.empty:
        for role_name, grp in metrics_df.groupby("Role"):
            fig.add_trace(
                go.Scatter(
                    x=grp["NLOC"],
                    y=grp["Max_CCN"],
                    mode="markers+text",
                    name=role_name,
                    text=grp["File"],
                    textposition="top center",
                    marker=dict(size=grp["Methods"] * 2 + 8, opacity=0.8),
                    hovertemplate="<b>%{text}</b><br>NLOC: %{x}<br>Max CCN: %{y}<extra></extra>",
                ),
                row=1,
                col=1,
            )

    # Chart 2: Pie chart of Findings by Severity
    if not findings_df.empty:
        sev_counts = findings_df["severity"].value_counts()
        color_map = {"HIGH": "#EF553B", "MEDIUM": "#FECB52", "LOW": "#00CC96"}
        fig.add_trace(
            go.Pie(
                labels=sev_counts.index,
                values=sev_counts.values,
                hole=0.4,
                marker=dict(colors=[color_map.get(s, "#636EFA") for s in sev_counts.index]),
                name="Severity",
            ),
            row=1,
            col=2,
        )

        # Chart 3: Bar chart of Findings by Category
        cat_counts = findings_df["category"].value_counts()
        fig.add_trace(
            go.Bar(
                x=cat_counts.index,
                y=cat_counts.values,
                marker_color="#636EFA",
                name="Findings by Category",
                showlegend=False,
            ),
            row=2,
            col=1,
        )
    else:
        fig.add_annotation(text="0 Audit Issues Found!", x=0.8, y=0.8, xref="paper", yref="paper", showarrow=False)

    # Chart 4: Bar chart of NLOC by Role
    if not metrics_df.empty:
        role_nloc = metrics_df.groupby("Role")["NLOC"].sum().sort_values(ascending=False)
        fig.add_trace(
            go.Bar(
                x=role_nloc.index,
                y=role_nloc.values,
                marker_color="#00CC96",
                name="NLOC by Role",
                showlegend=False,
            ),
            row=2,
            col=2,
        )

    fig.update_layout(
        title_text=f"WPF Offline Static Analysis & Security Dashboard — {repo_path.name}",
        height=850,
        template="plotly_dark",
        showlegend=True,
    )
    fig.update_xaxes(title_text="Lines of Code (NLOC)", row=1, col=1)
    fig.update_yaxes(title_text="Max Cyclomatic Complexity", row=1, col=1)

    # Embed completely offline (include_plotlyjs=True bundles Plotly JS inside the HTML)
    fig.write_html(output_path, include_plotlyjs=True)


# --- CLI Entry Point ---
@app.command()
def audit(
    repo_path: Path = typer.Argument(..., help="Path to local WPF solution/repository"),
    max_ccn: int = typer.Option(8, help="Max Cyclomatic Complexity threshold"),
    export_html: bool = typer.Option(False, help="Export Rich terminal report to offline HTML"),
    export_dashboard: bool = typer.Option(True, help="Generate interactive offline Plotly dashboard HTML"),
    export_excel: bool = typer.Option(False, help="Export metrics & findings to Excel (.xlsx)"),
):
    if not repo_path.exists():
        console.print(f"[bold red]Error:[/bold red] Path '{repo_path}' does not exist.")
        raise typer.Exit(code=1)

    report_console = Console(record=export_html)
    git_info = analyze_git_history(repo_path)

    cs_files = [
        f
        for f in repo_path.rglob("*.cs")
        if not any(ig in f.parts for ig in ["bin", "obj", ".git"])
        and not f.name.endswith((".g.cs", ".g.i.cs", "AssemblyInfo.cs"))
    ]
    xaml_files = [
        f
        for f in repo_path.rglob("*.xaml")
        if not any(ig in f.parts for ig in ["bin", "obj", ".git"])
    ]
    config_files = [
        f
        for f in repo_path.rglob("*")
        if not any(ig in f.parts for ig in ["bin", "obj", ".git"])
        and (f.suffix.lower() == ".csproj" or f.name.lower() in {"app.config", "web.config"})
    ]

    report_console.print(
        Panel(
            f"[bold cyan]WPF Solution:[/bold cyan] {repo_path.resolve()}"
            f"[bold cyan]Git Branch:[/bold cyan] {git_info['branch']} | "
            f"[bold cyan]C# Files:[/bold cyan] {len(cs_files)} | "
            f"[bold cyan]XAML Views:[/bold cyan] {len(xaml_files)} | "
            f"[bold cyan]Project/Config Files:[/bold cyan] {len(config_files)}",
            title="Offline WPF Architecture, Security & Config Auditor",
            border_style="bright_blue",
        )
    )

    all_findings: List[WPFFinding] = []

    for cs_file in track(cs_files, description="Scanning C# / ViewModels..."):
        all_findings.extend(scan_wpf_csharp(cs_file))
        all_findings.extend(scan_complexity(cs_file, max_ccn))

    for xaml_file in track(xaml_files, description="Scanning XAML Views..."):
        all_findings.extend(scan_wpf_xaml(xaml_file))

    for cfg_file in track(config_files, description="Auditing .csproj & App.config..."):
        all_findings.extend(scan_csproj_and_config(cfg_file))

    # 1. Render C# Architecture & Metrics Table
    metrics_df = build_csharp_metrics(cs_files, report_console)

    # 2. Render Findings Table
    table = Table(title=f"WPF Audit Findings ({len(all_findings)} Issues)")
    table.add_column("Severity", style="bold")
    table.add_column("Layer", style="blue")
    table.add_column("Category", style="cyan")
    table.add_column("File : Line", style="magenta")
    table.add_column("Details")

    sev_order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    sev_colors = {"HIGH": "red", "MEDIUM": "yellow", "LOW": "green"}

    sorted_findings = sorted(all_findings, key=lambda x: sev_order.get(x.severity, 3))
    for f in sorted_findings:
        c = sev_colors.get(f.severity, "white")
        table.add_row(f"[{c}]{f.severity}[/{c}]", f.layer, f.category, f"{f.file}:{f.line}", f.message)

    report_console.print(table)

    # 3. Export Reports
    findings_df = pd.DataFrame([f.model_dump() for f in sorted_findings])

    if export_dashboard:
        generate_plotly_dashboard(repo_path, metrics_df, findings_df, "wpf_interactive_dashboard.html")
        console.print("[bold green]Saved offline interactive Plotly dashboard -> wpf_interactive_dashboard.html[/bold green]")

    if export_html:
        report_console.save_html("wpf_audit_report.html")
        console.print("[bold green]Saved offline Rich terminal report -> wpf_audit_report.html[/bold green]")

    if export_excel:
        with pd.ExcelWriter("wpf_audit_report.xlsx", engine="openpyxl") as writer:
            metrics_df.to_excel(writer, sheet_name="CSharp_Metrics", index=False)
            findings_df.to_excel(writer, sheet_name="Audit_Findings", index=False)
        console.print("[bold green]Saved Excel workbook -> wpf_audit_report.xlsx[/bold green]")


if __name__ == "__main__":
    app()