r"""
================================================================================
C# Boilerplate & MVVM / INotifyPropertyChanged Code Generator
================================================================================

HOW TO USE THIS TOOL:

1. GENERAL HELP
   View all commands:
     python csharp_mvvm_gen.py --help

   View options for a specific command:
     python csharp_mvvm_gen.py gen-vm --help
     python csharp_mvvm_gen.py gen-xaml --help
     python csharp_mvvm_gen.py gen-mock --help

2. GENERATE MVVM VIEWMODEL (SINGLE FILE OR ENTIRE FOLDER)
   Supports standard classes, records, and positional records (e.g., record TaskItem(int Id, string Title);)

   CommunityToolkit.Mvvm ([ObservableProperty] + ObservableObject) [Default]:
     python csharp_mvvm_gen.py gen-vm Models\TaskItem.cs

   Classic INotifyPropertyChanged (backing fields + SetProperty):
     python csharp_mvvm_gen.py gen-vm Models\TaskItem.cs --style classic

   Model-Wrapping ViewModel (wraps an underlying _model instance with SetProperty):
     python csharp_mvvm_gen.py gen-vm Models\TaskItem.cs --wrap

   Batch-convert an entire Models\ folder into ViewModels\ at once:
     python csharp_mvvm_gen.py gen-vm Models\ --out-dir ViewModels\
     python csharp_mvvm_gen.py gen-vm Models\ --out-dir ViewModels\ --wrap

   Save single ViewModel to a specific .cs file:
     python csharp_mvvm_gen.py gen-vm Models\TaskItem.cs --out ViewModels\TaskItemViewModel.cs

3. GENERATE XAML DATAGRID OR FORM BINDINGS
   Generate a WPF/WinUI DataGrid bound to the model's properties:
     python csharp_mvvm_gen.py gen-xaml Models\TaskItem.cs --layout datagrid

   Generate a two-column Label + TextBox/CheckBox/DatePicker Form:
     python csharp_mvvm_gen.py gen-xaml Models\TaskItem.cs --layout form

4. GENERATE MOCK JSON TEST DATA
   Generate 5 realistic mock JSON items inferred from C# property names/types:
     python csharp_mvvm_gen.py gen-mock Models\TaskItem.cs --count 5
================================================================================
"""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional
import uuid

import orjson
import tree_sitter_c_sharp as tscsharp
import typer
from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from tree_sitter import Language, Parser

app = typer.Typer(help="C# MVVM ViewModel, XAML Binding & Mock JSON Generator")
console = Console()

CS_LANGUAGE = Language(tscsharp.language())
parser = Parser(CS_LANGUAGE)


# ---------------------------------------------------------
# 1. Tree-sitter C# Model & Positional Record Parser
# ---------------------------------------------------------
def to_camel_case(name: str) -> str:
    if not name:
        return name
    return name[0].lower() + name[1:]


def to_label(name: str) -> str:
    """Converts PascalCase property name into readable UI header (e.g., CreatedDate -> Created Date)."""
    result = []
    for i, ch in enumerate(name):
        if i > 0 and ch.isupper() and not name[i - 1].isupper():
            result.append(" ")
        result.append(ch)
    return "".join(result)


def parse_csharp_model(cs_path: Path) -> Dict:
    """
    Parses namespace, class/record name, standard properties ({ get; set; }),
    and positional record parameters (e.g., public record Item(int Id, string Name);).
    """
    source_bytes = cs_path.read_bytes()
    tree = parser.parse(source_bytes)
    root = tree.root_node

    raw_namespace = "MyApp.Models"
    vm_namespace = "MyApp.ViewModels"
    class_name = cs_path.stem
    properties: List[Dict[str, str]] = []
    seen_names = set()

    def add_prop(prop_type: str, prop_name: str):
        if prop_name and prop_name not in seen_names:
            seen_names.add(prop_name)
            properties.append({"type": prop_type.strip(), "name": prop_name.strip()})

    def walk(node):
        nonlocal raw_namespace, vm_namespace, class_name

        if node.type in ("namespace_declaration", "file_scoped_namespace_declaration"):
            name_node = node.child_by_field_name("name")
            if name_node:
                raw_namespace = source_bytes[name_node.start_byte : name_node.end_byte].decode("utf-8")
                if ".Models" in raw_namespace:
                    vm_namespace = raw_namespace.replace(".Models", ".ViewModels")
                else:
                    vm_namespace = f"{raw_namespace}.ViewModels"

        elif node.type in ("class_declaration", "record_declaration"):
            name_node = node.child_by_field_name("name")
            if name_node:
                class_name = source_bytes[name_node.start_byte : name_node.end_byte].decode("utf-8")

            # Support C# positional record parameters: public record TaskItem(int Id, string Title);
            if node.type == "record_declaration":
                params_node = node.child_by_field_name("parameters")
                if params_node:
                    for param in params_node.children:
                        if param.type == "parameter":
                            p_type_node = param.child_by_field_name("type")
                            p_name_node = param.child_by_field_name("name")
                            if p_type_node and p_name_node:
                                p_type = source_bytes[p_type_node.start_byte : p_type_node.end_byte].decode("utf-8")
                                p_name = source_bytes[p_name_node.start_byte : p_name_node.end_byte].decode("utf-8")
                                add_prop(p_type, p_name)

        elif node.type == "property_declaration":
            type_node = node.child_by_field_name("type")
            name_node = node.child_by_field_name("name")
            if type_node and name_node:
                prop_type = source_bytes[type_node.start_byte : type_node.end_byte].decode("utf-8")
                prop_name = source_bytes[name_node.start_byte : name_node.end_byte].decode("utf-8")
                add_prop(prop_type, prop_name)

        for child in node.children:
            walk(child)

    walk(root)
    return {
        "model_namespace": raw_namespace,
        "namespace": vm_namespace,
        "class_name": class_name,
        "properties": properties,
    }


# ---------------------------------------------------------
# 2. Code Generators (MVVM, Wrapper VM, XAML, Mock JSON)
# ---------------------------------------------------------
def build_toolkit_vm(model: Dict) -> str:
    vm_name = f"{model['class_name']}ViewModel"
    lines = [
        "using System;",
        "using System.Collections.Generic;",
        f"using {model['model_namespace']};",
        "using CommunityToolkit.Mvvm.ComponentModel;",
        "using CommunityToolkit.Mvvm.Input;",
        "",
        f"namespace {model['namespace']};",
        "",
        f"public partial class {vm_name} : ObservableObject",
        "{",
    ]

    for prop in model["properties"]:
        field_name = f"_{to_camel_case(prop['name'])}"
        default_init = " = string.Empty;" if prop["type"] == "string" else ";"
        lines.append("    [ObservableProperty]")
        lines.append(f"    private {prop['type']} {field_name}{default_init}")
        lines.append("")

    lines.extend([
        "    [RelayCommand]",
        "    private void Save()",
        "    {",
        "        // TODO: Add save logic",
        "    }",
        "}",
    ])
    return "\n".join(lines)


def build_classic_vm(model: Dict) -> str:
    vm_name = f"{model['class_name']}ViewModel"
    lines = [
        "using System;",
        "using System.Collections.Generic;",
        f"using {model['model_namespace']};",
        "using System.ComponentModel;",
        "using System.Runtime.CompilerServices;",
        "",
        f"namespace {model['namespace']}",
        "{",
        f"    public class {vm_name} : INotifyPropertyChanged",
        "    {",
        "        public event PropertyChangedEventHandler? PropertyChanged;",
        "",
    ]

    for prop in model["properties"]:
        p_type = prop["type"]
        p_name = prop["name"]
        field_name = f"_{to_camel_case(p_name)}"
        default_init = " = string.Empty;" if p_type == "string" else ";"

        lines.extend([
            f"        private {p_type} {field_name}{default_init}",
            f"        public {p_type} {p_name}",
            "        {",
            f"            get => {field_name};",
            f"            set => SetProperty(ref {field_name}, value);",
            "        }",
            "",
        ])

    lines.extend([
        "        protected bool SetProperty<T>(ref T field, T newValue, [CallerMemberName] string? propertyName = null)",
        "        {",
        "            if (EqualityComparer<T>.Default.Equals(field, newValue))",
        "                return false;",
        "            field = newValue;",
        "            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));",
        "            return true;",
        "        }",
        "    }",
        "}",
    ])
    return "\n".join(lines)


def build_wrapper_vm(model: Dict) -> str:
    """Generates a ViewModel that wraps an underlying _model instance using ObservableObject.SetProperty."""
    model_name = model["class_name"]
    vm_name = f"{model_name}ViewModel"
    lines = [
        "using System;",
        "using System.Collections.Generic;",
        "using CommunityToolkit.Mvvm.ComponentModel;",
        f"using {model['model_namespace']};",
        "",
        f"namespace {model['namespace']};",
        "",
        f"public partial class {vm_name} : ObservableObject",
        "{",
        f"    private readonly {model_name} _model;",
        "",
        f"    public {vm_name}({model_name} model)",
        "    {",
        "        _model = model ?? throw new ArgumentNullException(nameof(model));",
        "    }",
        "",
        f"    public {model_name} Model => _model;",
        "",
    ]

    for prop in model["properties"]:
        p_type = prop["type"]
        p_name = prop["name"]
        lines.extend([
            f"    public {p_type} {p_name}",
            "    {",
            f"        get => _model.{p_name};",
            f"        set => SetProperty(_model.{p_name}, value, _model, (m, v) => m.{p_name} = v);",
            "    }",
            "",
        ])

    lines.append("}")
    return "\n".join(lines)


def build_xaml_datagrid(model: Dict) -> str:
    lines = [
        f'<DataGrid ItemsSource="{{Binding {model["class_name"]}s}}"',
        '          AutoGenerateColumns="False"',
        '          CanUserAddRows="False"',
        '          IsReadOnly="True">',
        "    <DataGrid.Columns>",
    ]
    for prop in model["properties"]:
        p_name = prop["name"]
        p_type = prop["type"].rstrip("?")
        header = to_label(p_name)

        col_tag = "DataGridCheckBoxColumn" if p_type == "bool" else "DataGridTextColumn"
        lines.append(f'        <{col_tag} Header="{header}" Binding="{{Binding {p_name}}}" Width="*" />')

    lines.extend([
        "    </DataGrid.Columns>",
        "</DataGrid>",
    ])
    return "\n".join(lines)


def build_xaml_form(model: Dict) -> str:
    props = model["properties"]
    lines = ['<Grid Margin="12">']
    lines.append("    <Grid.ColumnDefinitions>")
    lines.append('        <ColumnDefinition Width="Auto" />')
    lines.append('        <ColumnDefinition Width="*" />')
    lines.append("    </Grid.ColumnDefinitions>")
    lines.append("    <Grid.RowDefinitions>")
    for _ in props:
        lines.append('        <RowDefinition Height="Auto" />')
    lines.append("    </Grid.RowDefinitions>")
    lines.append("")

    for idx, prop in enumerate(props):
        p_name = prop["name"]
        p_type = prop["type"].rstrip("?")
        label = to_label(p_name)

        lines.append(f'    <TextBlock Grid.Row="{idx}" Grid.Column="0" Text="{label}:" VerticalAlignment="Center" Margin="0,0,12,8" />')
        if p_type == "bool":
            lines.append(f'    <CheckBox Grid.Row="{idx}" Grid.Column="1" IsChecked="{{Binding {p_name}, Mode=TwoWay}}" Margin="0,0,0,8" />')
        elif p_type in ("DateTime", "DateTimeOffset", "DateOnly"):
            lines.append(f'    <DatePicker Grid.Row="{idx}" Grid.Column="1" SelectedDate="{{Binding {p_name}, Mode=TwoWay}}" Margin="0,0,0,8" />')
        else:
            lines.append(f'    <TextBox Grid.Row="{idx}" Grid.Column="1" Text="{{Binding {p_name}, UpdateSourceTrigger=PropertyChanged}}" Margin="0,0,0,8" />')

    lines.append("</Grid>")
    return "\n".join(lines)


def fake_value(prop_name: str, prop_type: str, index: int):
    base_type = prop_type.rstrip("?")
    low_name = prop_name.lower()

    if base_type == "Guid":
        return str(uuid.uuid4())
    if base_type == "bool":
        return index % 2 == 0
    if base_type in ("int", "long", "short", "byte"):
        return (index + 1) * 10 if "count" in low_name or "qty" in low_name else index + 1
    if base_type in ("double", "float", "decimal"):
        return round(49.95 * (index + 1), 2)
    if base_type in ("DateTime", "DateTimeOffset"):
        return (datetime.now() - timedelta(days=index)).isoformat()
    if base_type == "string":
        if "email" in low_name:
            return f"user{index + 1}@example.com"
        if "status" in low_name:
            return ["Active", "Pending", "Completed"][index % 3]
        if "name" in low_name or "title" in low_name:
            return f"Sample {to_label(prop_name)} {index + 1}"
        return f"{prop_name}_{index + 1}"
    return None


def render_vm_code(model: Dict, style: str, wrap: bool) -> str:
    if wrap:
        return build_wrapper_vm(model)
    if style.lower() == "classic":
        return build_classic_vm(model)
    return build_toolkit_vm(model)


# ---------------------------------------------------------
# 3. CLI Commands
# ---------------------------------------------------------
@app.command("gen-vm")
def gen_vm(
    target: Path = typer.Argument(..., exists=True, help="Path to a .cs model file OR a folder of .cs models"),
    style: str = typer.Option("toolkit", help="MVVM style: 'toolkit' (CommunityToolkit.Mvvm) or 'classic' (INotifyPropertyChanged)"),
    wrap: bool = typer.Option(False, "--wrap", help="Generate a Model-Wrapping ViewModel around an underlying _model instance"),
    out: Optional[Path] = typer.Option(None, help="Output .cs file path (for single-file mode)"),
    out_dir: Optional[Path] = typer.Option(None, help="Output directory (for batch folder mode)"),
):
    """Generates MVVM ViewModels from a single C# model file or an entire folder of models."""
    # Batch Folder Mode
    if target.is_dir():
        cs_files = sorted(target.glob("*.cs"))
        if not cs_files:
            console.print(f"[yellow]No .cs files found in {target}[/yellow]")
            raise typer.Exit(1)

        dest_dir = out_dir or (target.parent / "ViewModels")
        dest_dir.mkdir(parents=True, exist_ok=True)

        table = Table(title=f"Batch MVVM ViewModel Generation ({target} -> {dest_dir})")
        table.add_column("Source Model", style="cyan")
        table.add_column("Generated ViewModel", style="green")
        table.add_column("Properties", justify="right")
        table.add_column("Status", justify="center")

        generated_count = 0
        for cs_file in cs_files:
            model = parse_csharp_model(cs_file)
            if not model["properties"]:
                table.add_row(cs_file.name, "—", "0", "[dim]Skipped (no properties)[/dim]")
                continue

            code = render_vm_code(model, style, wrap)
            vm_filename = f"{model['class_name']}ViewModel.cs"
            (dest_dir / vm_filename).write_text(code, encoding="utf-8")
            generated_count += 1
            table.add_row(cs_file.name, vm_filename, str(len(model["properties"])), "[bold green]OK[/bold green]")

        console.print(table)
        console.print(Panel.fit(f"Generated [bold]{generated_count}[/bold] ViewModel(s) in [bold cyan]{dest_dir.resolve()}[/bold cyan]", border_style="green"))
        return

    # Single File Mode
    model = parse_csharp_model(target)
    if not model["properties"]:
        console.print(f"[yellow]No public properties or record parameters found in {target.name}[/yellow]")
        raise typer.Exit(1)

    code = render_vm_code(model, style, wrap)

    target_out = out
    if not target_out and out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        target_out = out_dir / f"{model['class_name']}ViewModel.cs"

    if target_out:
        target_out.parent.mkdir(parents=True, exist_ok=True)
        target_out.write_text(code, encoding="utf-8")
        console.print(Panel.fit(f"Generated [bold cyan]{target_out}[/bold cyan] ({len(model['properties'])} properties)", border_style="green"))
    else:
        console.print(Syntax(code, "csharp", theme="monokai", line_numbers=True))


@app.command("gen-xaml")
def gen_xaml(
    cs_file: Path = typer.Argument(..., exists=True, help="Path to C# model/ViewModel .cs file"),
    layout: str = typer.Option("datagrid", help="XAML layout type: 'datagrid' or 'form'"),
    out: Optional[Path] = typer.Option(None, help="Optional output .xaml snippet path"),
):
    """Generates a WPF/WinUI DataGrid or Form Grid bound to all properties in a C# class or record."""
    model = parse_csharp_model(cs_file)
    if not model["properties"]:
        console.print(f"[yellow]No public properties or record parameters found in {cs_file.name}[/yellow]")
        raise typer.Exit(1)

    xaml = build_xaml_form(model) if layout.lower() == "form" else build_xaml_datagrid(model)

    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(xaml, encoding="utf-8")
        console.print(Panel.fit(f"Generated XAML snippet at [bold cyan]{out}[/bold cyan]", border_style="green"))
    else:
        console.print(Syntax(xaml, "xml", theme="monokai", line_numbers=True))


@app.command("gen-mock")
def gen_mock(
    cs_file: Path = typer.Argument(..., exists=True, help="Path to C# model .cs file"),
    count: int = typer.Option(3, help="Number of mock JSON records to generate"),
    out: Optional[Path] = typer.Option(None, help="Optional output .json file path"),
):
    """Generates realistic mock JSON test fixtures inferred from C# property names and types."""
    model = parse_csharp_model(cs_file)
    if not model["properties"]:
        console.print(f"[yellow]No public properties or record parameters found in {cs_file.name}[/yellow]")
        raise typer.Exit(1)

    records = [
        {prop["name"]: fake_value(prop["name"], prop["type"], i) for prop in model["properties"]}
        for i in range(count)
    ]

    json_str = orjson.dumps(records, option=orjson.OPT_INDENT_2).decode("utf-8")

    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json_str, encoding="utf-8")
        console.print(Panel.fit(f"Saved {count} mock records to [bold cyan]{out}[/bold cyan]", border_style="green"))
    else:
        console.print(Syntax(json_str, "json", theme="monokai", line_numbers=True))


if __name__ == "__main__":
    app()