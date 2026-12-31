from collections import Counter
from datetime import datetime
import html
from pathlib import Path
import re
import webbrowser
import xml.etree.ElementTree as ET
import xml.parsers.expat


def parse_xaml_with_lines(file_path):
    """Parses XAML using expat and returns (root_element, {element: line_number})."""
    parser = xml.parsers.expat.ParserCreate()
    tb = ET.TreeBuilder()
    line_map = {}

    def start_element(name, attrs):
        elem = tb.start(name, attrs)
        line_map[elem] = parser.CurrentLineNumber

    parser.StartElementHandler = start_element
    parser.EndElementHandler = tb.end
    parser.CharacterDataHandler = tb.data

    with open(file_path, 'rb') as f:
        parser.ParseFile(f)

    return tb.close(), line_map


def strip_ns(tag):
    return tag.split('}', 1)[-1] if '}' in tag else tag


def collect_global_resources(solution_dir):
    """Scans App.xaml and ResourceDictionaries (e.g., Resources/Styles/*.xaml) for x:Key definitions."""
    global_keys = set()
    for xaml_file in Path(solution_dir).rglob('*.xaml'):
        if 'obj' in xaml_file.parts or 'bin' in xaml_file.parts:
            continue
        try:
            root, _ = parse_xaml_with_lines(xaml_file)
            root_tag = strip_ns(root.tag)
            if xaml_file.name.lower() == 'app.xaml' or root_tag == 'ResourceDictionary':
                for elem in root.iter():
                    attribs = {strip_ns(k): v for k, v in elem.attrib.items()}
                    if 'Key' in attribs:
                        global_keys.add(attribs['Key'])
        except Exception:
            continue
    return global_keys


def collect_csharp_members(solution_dir):
    """Scans all .cs files for public properties, [ObservableProperty] fields, and [RelayCommand] methods."""
    all_members = set()

    # Standard C# properties: public string StoreName { get; set; }
    prop_pattern = re.compile(
        r'\bpublic\s+(?:virtual\s+|override\s+|new\s+|static\s+)?'
        r'[\w<>\[\],\?\s]+\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*(?:\{|=>)'
    )

    # CommunityToolkit.Mvvm [ObservableProperty] fields (_storeName -> StoreName)
    obs_field_pattern = re.compile(
        r'\[ObservableProperty\]\s*(?:\[.*?\]\s*)*'
        r'(?:private|protected|internal)?\s*[\w<>\[\],\?\s]+\s+_?([a-zA-Z][a-zA-Z0-9_]*)\s*[;=]'
    )

    # CommunityToolkit.Mvvm [RelayCommand] methods (UploadLogo -> UploadLogoCommand)
    relay_cmd_pattern = re.compile(
        r'\[RelayCommand(?:\(.*?\))?\]\s*(?:\[.*?\]\s*)*'
        r'(?:public|private|protected|internal|async|Task|void|\s)+([a-zA-Z_][a-zA-Z0-9_]*)\s*\('
    )

    for cs_file in Path(solution_dir).rglob('*.cs'):
        if 'obj' in cs_file.parts or 'bin' in cs_file.parts:
            continue
        try:
            content = cs_file.read_text(encoding='utf-8', errors='ignore')
            for match in prop_pattern.findall(content):
                all_members.add(match)
            for field in obs_field_pattern.findall(content):
                all_members.add(field[0].upper() + field[1:])
            for method in relay_cmd_pattern.findall(content):
                cmd_name = method[:-5] if method.endswith('Async') else method
                all_members.add(cmd_name + 'Command')
        except Exception:
            continue

    return all_members

def get_code_behind_methods(xaml_file):
    """Reads the matching .xaml.cs file and extracts declared C# method names."""
    cs_file = Path(str(xaml_file) + '.cs')
    if not cs_file.exists():
        return None
    try:
        content = cs_file.read_text(encoding='utf-8', errors='ignore')
        methods = re.findall(
            r'\b(?:public|private|protected|internal|static|async|\s)+'
            r'[\w<>\[\],\s]+\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\(',
            content,
        )
        return set(methods)
    except Exception:
        return None


def extract_binding_root(binding_expr):
    """Extracts the primary property/command name from a {Binding ...} expression."""
    if any(k in binding_expr for k in ('ElementName=', 'RelativeSource=', 'Source={StaticResource')):
        return None

    path_match = re.search(r'Path\s*=\s*([a-zA-Z0-9_.]+)', binding_expr)
    if not path_match:
        path_match = re.search(r'\{\s*Binding\s+([a-zA-Z0-9_.]+)', binding_expr)

    if path_match:
        full_path = path_match.group(1)
        root_prop = full_path.split('.')[0]
        if root_prop not in {
            'Mode', 'Converter', 'StringFormat', 'UpdateSourceTrigger',
            'FallbackValue', 'TargetNullValue', 'Source', 'Path'
        }:
            return root_prop
    return None


def analyze_maui_xaml(xaml_file, root_path, global_resources, csharp_members):
    issues = []
    rel_path = str(xaml_file.relative_to(root_path))

    def add_issue(severity, line, category, message):
        issues.append({
            'file': rel_path,
            'line': str(line),
            'severity': severity,
            'category': category,
            'message': message,
        })

    # 1. XML Syntax & Encoding Validation
    try:
        root, line_map = parse_xaml_with_lines(xaml_file)
    except xml.parsers.expat.ExpatError as e:
        add_issue('CRITICAL', e.lineno, 'XML Syntax', f'Malformed XML: {e}')
        return issues
    except UnicodeDecodeError:
        add_issue('CRITICAL', '-', 'Encoding', 'File is not valid UTF-8.')
        return issues

    declared_names = []
    local_resources = set()
    referenced_resources = []
    code_behind_methods = get_code_behind_methods(xaml_file)

    maui_events = {
        'Clicked', 'Pressed', 'Released', 'TextChanged', 'Completed',
        'SelectionChanged', 'Toggled', 'DateSelected', 'SelectedIndexChanged',
        'Appearing', 'Disappearing', 'Loaded', 'Unloaded', 'Tapped'
    }

    # 2. Collect local x:Key resources
    for elem in root.iter():
        attribs = {strip_ns(k): v for k, v in elem.attrib.items()}
        if 'Key' in attribs:
            local_resources.add(attribs['Key'])

    # 3. Traverse elements with parent & DataTemplate context
    def traverse(elem, inside_scroll=False, inside_template=False):
        tag = strip_ns(elem.tag)
        line = line_map.get(elem, '?')
        attribs = {strip_ns(k): v for k, v in elem.attrib.items()}
        elem_name = attribs.get('Name') or attribs.get('Uid') or 'Unnamed'

        if 'Name' in attribs:
            declared_names.append((attribs['Name'], line))

        # MAUI Check 1: Deprecated <Frame> control
        if tag == 'Frame':
            add_issue(
                'WARNING', line, 'MAUI Deprecation',
                f'<Frame> ({elem_name}) is deprecated in .NET MAUI. Use <Border StrokeShape="RoundRectangle ..."> instead.'
            )

        # MAUI Check 2: Nested ScrollView / CollectionView / ListView traps
        is_scrollable = tag in {'ScrollView', 'CollectionView', 'ListView'}
        if is_scrollable and inside_scroll:
            add_issue(
                'WARNING', line, 'Layout / Scroll Trap',
                f'<{tag}> ({elem_name}) is nested inside a parent ScrollView. This causes touch gesture conflicts and breaks virtualization.'
            )

        # MAUI Check 3: Grid Row/Column Out-of-Bounds (supports both RowDefinitions="*,*" and <Grid.RowDefinitions>)
        if tag == 'Grid':
            row_defs = 0
            col_defs = 0
            if 'RowDefinitions' in attribs:
                row_defs = len([r for r in attribs['RowDefinitions'].split(',') if r.strip()])
            if 'ColumnDefinitions' in attribs:
                col_defs = len([c for c in attribs['ColumnDefinitions'].split(',') if c.strip()])

            for child in elem:
                c_tag = strip_ns(child.tag)
                if c_tag == 'Grid.RowDefinitions':
                    row_defs = len(child)
                elif c_tag == 'Grid.ColumnDefinitions':
                    col_defs = len(child)

            max_rows = max(1, row_defs)
            max_cols = max(1, col_defs)

            for child in elem:
                c_tag = strip_ns(child.tag)
                if c_tag.startswith('Grid.'):
                    continue
                c_line = line_map.get(child, '?')
                c_attribs = {strip_ns(k): v for k, v in child.attrib.items()}
                c_name = c_attribs.get('Name', 'Unnamed')

                if 'Grid.Row' in c_attribs and c_attribs['Grid.Row'].isdigit():
                    r_idx = int(c_attribs['Grid.Row'])
                    if r_idx >= max_rows:
                        add_issue(
                            'ERROR', c_line, 'Grid Layout',
                            f'<{c_tag}> ({c_name}) uses Grid.Row="{r_idx}", but Grid only defines {max_rows} row(s).'
                        )
                if 'Grid.Column' in c_attribs and c_attribs['Grid.Column'].isdigit():
                    c_idx = int(c_attribs['Grid.Column'])
                    if c_idx >= max_cols:
                        add_issue(
                            'ERROR', c_line, 'Grid Layout',
                            f'<{c_tag}> ({c_name}) uses Grid.Column="{c_idx}", but Grid only defines {max_cols} column(s).'
                        )

        # Attribute, Binding, Event & Resource Validation
        for attr_key, attr_val in attribs.items():
            val = attr_val.strip()

            if val == '':
                add_issue(
                    'WARNING', line, 'Empty Attribute',
                    f"Empty attribute '{attr_key}' on <{tag}> ({elem_name})."
                )
                continue

            if val.startswith('{') and not val.endswith('}'):
                add_issue(
                    'ERROR', line, 'Markup Syntax',
                    f"Unclosed Markup Extension in '{attr_key}' on <{tag}>: {val}"
                )
                continue

            if '{Binding' in val:
                if re.match(r'^\{\s*Binding\s*\}$', val):
                    add_issue('INFO', line, 'Binding',
                        f"Bare '{{Binding}}' in '{attr_key}' on <{tag}> ({elem_name})."
                    )
                else:
                    bound_prop = extract_binding_root(val)
                    if bound_prop and csharp_members and bound_prop not in csharp_members:
                        add_issue(
                            'WARNING', line, 'ViewModel Binding',
                            f"Binding '{bound_prop}' on <{tag}>.{attr_key} was not found in any C# ViewModel/Model."
                        )

            # MAUI Check 4: Command inside DataTemplate without RelativeSource
            if inside_template and attr_key == 'Command' and 'RelativeSource' not in val and 'Source=' not in val:
                add_issue(
                    'WARNING', line, 'DataTemplate Scope',
                    f"Command '{val}' on <{tag}> is inside a DataTemplate. Verify it exists on the item model, or use RelativeSource AncestorType to target the page ViewModel."
                )

            # MAUI Check 5: Unnecessary Mode=TwoWay on read-only properties
            if 'Mode=TwoWay' in val and (attr_key == 'IsVisible' or (tag == 'Label' and attr_key == 'Text')):
                add_issue(
                    'INFO', line, 'Binding Mode',
                    f"Unnecessary 'Mode=TwoWay' on <{tag}>.{attr_key}. Use default OneWay binding for read-only UI properties."
                )

            # StaticResource / DynamicResource reference
            res_match = re.search(r'\{\s*(?:StaticResource|DynamicResource)\s+([^\s\}]+)', val)
            if res_match:
                referenced_resources.append((res_match.group(1), tag, elem_name, line))

            # Code-Behind Event Handler Validation
            if attr_key in maui_events and not val.startswith('{'):
                if code_behind_methods is not None and val not in code_behind_methods:
                    add_issue(
                        'ERROR', line, 'Code-Behind Event',
                        f"Event handler '{val}' on <{tag}>.{attr_key} not found in {xaml_file.name}.cs."
                    )

        # Recurse into children
        next_scroll = inside_scroll or (tag == 'ScrollView')
        next_template = inside_template or (tag == 'DataTemplate')
        for child in elem:
            traverse(child, next_scroll, next_template)

    traverse(root)

    # 4. Post-Traversal Checks
    name_counts = Counter(name for name, _ in declared_names)
    for name, count in name_counts.items():
        if count > 1:
            lines = ', '.join(str(ln) for n, ln in declared_names if n == name)
            add_issue(
                'ERROR', lines, 'Duplicate Name',
                f"Duplicate x:Name '{name}' found {count} times."
            )

    all_available_resources = local_resources.union(global_resources)
    for res_key, tag, elem_name, line in referenced_resources:
        if res_key not in all_available_resources:
            add_issue(
                'WARNING', line, 'Missing Resource',
                f"Resource '{res_key}' on <{tag}> ({elem_name}) not found locally or in App.xaml/Styles."
            )

    return issues


def generate_html_report(issues, solution_folder, file_count, output_path):
    """Generates a filterable HTML report for team review."""
    counts = Counter(i['severity'] for i in issues)
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    rows_html = ''
    for item in issues:
        sev = item['severity']
        rows_html += f"""
        <tr data-severity="{sev}">
            <td><span class="badge {sev.lower()}">{sev}</span></td>
            <td class="file-col">{html.escape(item['file'])}</td>
            <td class="line-col">{html.escape(item['line'])}</td>
            <td>{html.escape(item['category'])}</td>
            <td>{html.escape(item['message'])}</td>
        </tr>"""

    if not issues:
        rows_html = '<tr><td colspan="5" style="text-align:center; padding: 24px; color: #16a34a; font-weight: bold;">No issues detected across the .NET MAUI solution!</td></tr>'

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>.NET MAUI XAML Audit Report</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f8fafc; color: #1e293b; margin: 0; padding: 24px; }}
  .container {{ max-width: 1200px; margin: auto; }}
  .header {{ background: #1e1b4b; color: white; padding: 20px 24px; border-radius: 8px; margin-bottom: 20px; }}
  .header h1 {{ margin: 0 0 6px 0; font-size: 22px; }}
  .header p {{ margin: 0; color: #c7d2fe; font-size: 13px; }}
  .cards {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin-bottom: 20px; }}
  .card {{ background: white; padding: 16px; border-radius: 8px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); border-left: 4px solid #cbd5e1; }}
  .card.critical {{ border-color: #991b1b; }}
  .card.error {{ border-color: #dc2626; }}
  .card.warning {{ border-color: #d97706; }}
  .card.info {{ border-color: #2563eb; }}
  .card h3 {{ margin: 0; font-size: 12px; text-transform: uppercase; color: #64748b; }}
  .card .num {{ font-size: 26px; font-weight: bold; margin-top: 4px; }}
  .controls {{ display: flex; gap: 10px; margin-bottom: 16px; }}
  input[type="text"] {{ flex: 1; padding: 10px 14px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 14px; }}
  select {{ padding: 10px 14px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 14px; background: white; }}
  table {{ width: 100%; border-collapse: collapse; background: white; border-radius: 8px; overflow: hidden; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }}
  th {{ background: #f1f5f9; text-align: left; padding: 12px 14px; font-size: 12px; text-transform: uppercase; color: #475569; border-bottom: 1px solid #e2e8f0; }}
  td {{ padding: 12px 14px; border-bottom: 1px solid #f1f5f9; font-size: 14px; vertical-align: top; }}
  tr:hover {{ background: #f8fafc; }}
  .file-col {{ font-family: Consolas, monospace; font-weight: 600; color: #334155; }}
  .line-col {{ font-family: Consolas, monospace; color: #64748b; }}
  .badge {{ padding: 3px 8px; border-radius: 4px; font-size: 11px; font-weight: bold; color: white; }}
  .badge.critical {{ background: #991b1b; }}
  .badge.error {{ background: #dc2626; }}
  .badge.warning {{ background: #d97706; }}
  .badge.info {{ background: #2563eb; }}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <h1>.NET MAUI XAML Static Analysis Report</h1>
    <p>Solution: {html.escape(str(solution_folder))} &bull; Scanned {file_count} XAML file(s) &bull; Generated {timestamp}</p>
  </div>

  <div class="cards">
    <div class="card"><h3>Total Issues</h3><div class="num">{len(issues)}</div></div>
    <div class="card critical"><h3>Critical</h3><div class="num">{counts['CRITICAL']}</div></div>
    <div class="card error"><h3>Errors</h3><div class="num">{counts['ERROR']}</div></div>
    <div class="card warning"><h3>Warnings</h3><div class="num">{counts['WARNING']}</div></div>
    <div class="card info"><h3>Info</h3><div class="num">{counts['INFO']}</div></div>
  </div>

  <div class="controls">
    <input type="text" id="searchInput" onkeyup="filterTable()" placeholder="Filter by file name, category, or error message...">
    <select id="severityFilter" onchange="filterTable()">
      <option value="ALL">All Severities</option>
      <option value="CRITICAL">Critical Only</option>
      <option value="ERROR">Errors Only</option>
      <option value="WARNING">Warnings Only</option>
      <option value="INFO">Info Only</option>
    </select>
  </div>

  <table id="issuesTable">
    <thead>
      <tr>
        <th style="width: 90px;">Severity</th>
        <th style="width: 220px;">File</th>
        <th style="width: 70px;">Line</th>
        <th style="width: 150px;">Category</th>
        <th>Description</th>
      </tr>
    </thead>
    <tbody>
      {rows_html}
    </tbody>
  </table>
</div>

<script>
function filterTable() {{
  const search = document.getElementById("searchInput").value.toLowerCase();
  const severity = document.getElementById("severityFilter").value;
  const rows = document.querySelectorAll("#issuesTable tbody tr");

  rows.forEach(row => {{
    const rowSev = row.getAttribute("data-severity");
    const text = row.innerText.toLowerCase();
    const matchesSev = (severity === "ALL" || rowSev === severity);
    const matchesText = text.includes(search);
    row.style.display = (matchesSev && matchesText) ? "" : "none";
  }});
}}
</script>
</body>
</html>"""

    Path(output_path).write_text(html_content, encoding='utf-8')


def scan_maui_solution(solution_folder, html_report_path='maui_audit_report.html'):
    root_path = Path(solution_folder)
    if not root_path.exists():
        print(f'[CRITICAL] Folder not found: {solution_folder}')
        return

    xaml_files = [
        f for f in root_path.rglob('*.xaml')
        if 'obj' not in f.parts and 'bin' not in f.parts
    ]

    if not xaml_files:
        print(f'No .xaml files found in {solution_folder}')
        return

    print(f'Scanning {len(xaml_files)} MAUI XAML file(s) & indexing C# ViewModels...')
    global_resources = collect_global_resources(root_path)
    csharp_members = collect_csharp_members(root_path)
    print(f'Indexed {len(global_resources)} global XAML resource(s) and {len(csharp_members)} C# properties/commands.\n')

    all_issues = []
    for xaml_file in sorted(xaml_files):
        file_issues = analyze_maui_xaml(xaml_file, root_path, global_resources, csharp_members)
        all_issues.extend(file_issues)
        for issue in file_issues:
            print(f"[{issue['severity']}] {issue['file']} (Line {issue['line']}): {issue['message']}")

    report_file = Path(html_report_path).resolve()
    generate_html_report(all_issues, root_path, len(xaml_files), report_file)
    print(f'\nDone! Total issues: {len(all_issues)}. HTML report saved to: {report_file}')
    webbrowser.open(report_file.as_uri())


if __name__ == '__main__':
    # Update this path to your local SendBillz folder (keep the 'r' prefix!)
    solution_path = r'C:\Users\bramha\Downloads\SendBillz-master\SendBillz-master\SendBillz'
    scan_maui_solution(solution_path, html_report_path='maui_audit_report.html')
