import re
import xml.etree.ElementTree as ET
from collections import Counter


def analyze_wpf_xaml(file_path):
  issues = []

  # 1. XML Syntax & Encoding Validation
  try:
    tree = ET.parse(file_path)
    root = tree.getroot()
  except ET.ParseError as e:
    return [f'[CRITICAL] XML Syntax Error: {e}']
  except UnicodeDecodeError:
    return [
        '[CRITICAL] Encoding Error: File is not valid UTF-8 or is corrupted.'
    ]
  except FileNotFoundError:
    return [f'[CRITICAL] File not found: {file_path}']

  def strip_ns(tag):
    return tag.split('}', 1)[-1] if '}' in tag else tag

  declared_names = []
  defined_resources = set()
  referenced_resources = []

  # 2. Collect all locally defined x:Key resources first
  for elem in root.iter():
    attribs = {strip_ns(k): v for k, v in elem.attrib.items()}
    if 'Key' in attribs:
      defined_resources.add(attribs['Key'])

  # 3. Traverse elements for WPF-specific bugs
  for elem in root.iter():
    tag = strip_ns(elem.tag)
    attribs = {strip_ns(k): v for k, v in elem.attrib.items()}
    elem_name = attribs.get('Name') or attribs.get('Uid') or 'Unnamed'

    # Check A: Duplicate x:Name / Name (Causes compile-time/runtime crashes)
    if 'Name' in attribs:
      declared_names.append(attribs['Name'])

    # Check B: Grid Row/Column Out-of-Bounds Bugs
    if tag == 'Grid':
      row_defs = 0
      col_defs = 0
      for child in elem:
        child_tag = strip_ns(child.tag)
        if child_tag == 'Grid.RowDefinitions':
          row_defs = len(child)
        elif child_tag == 'Grid.ColumnDefinitions':
          col_defs = len(child)

      # WPF treats 0 definitions as 1 implicit row/column
      max_rows = max(1, row_defs)
      max_cols = max(1, col_defs)

      for child in elem:
        c_tag = strip_ns(child.tag)
        if c_tag.startswith('Grid.'):
          continue
        c_attribs = {strip_ns(k): v for k, v in child.attrib.items()}
        c_name = c_attribs.get('Name', 'Unnamed')

        if 'Grid.Row' in c_attribs and c_attribs['Grid.Row'].isdigit():
          r_idx = int(c_attribs['Grid.Row'])
          if r_idx >= max_rows:
            issues.append(
                f'[ERROR] Grid Out-of-Bounds: <{c_tag}> ({c_name}) uses'
                f' Grid.Row="{r_idx}", but Grid only has {max_rows} row(s).'
            )

        if 'Grid.Column' in c_attribs and c_attribs['Grid.Column'].isdigit():
          c_idx = int(c_attribs['Grid.Column'])
          if c_idx >= max_cols:
            issues.append(
                f'[ERROR] Grid Out-of-Bounds: <{c_tag}> ({c_name}) uses'
                f' Grid.Column="{c_idx}", but Grid only has {max_cols}'
                ' column(s).'
            )

    # Check C: Attribute & Binding Validation
    for attr_key, attr_val in attribs.items():
      val = attr_val.strip()

      # Empty Event Handlers or Properties
      if val == '':
        issues.append(
            f"[WARNING] Empty attribute '{attr_key}' on <{tag}> ({elem_name})."
        )

      # Malformed Markup Extensions (Unclosed curly braces)
      if val.startswith('{') and not val.endswith('}'):
        issues.append(
            f"[ERROR] Unclosed Markup Extension in '{attr_key}' on <{tag}>:"
            f' {val}'
        )

      # Empty Binding (e.g., Text="{Binding}" without Path when unintended, or "{Binding }")
      if re.match(r'^\{\s*Binding\s*\}$', val):
        issues.append(
            f"[INFO] Bare '{{Binding}}' in '{attr_key}' on <{tag}>"
            f' ({elem_name}). Verify whole DataContext binding is intentional.'
        )

      # Track StaticResource / DynamicResource calls
      res_match = re.search(
          r'\{\s*(?:StaticResource|DynamicResource)\s+([^\s\}]+)', val
      )
      if res_match:
        referenced_resources.append((res_match.group(1), tag, elem_name))

      # Hardcoded Width/Height on Layout Containers (Anti-pattern causing UI clipping)
      if (
          tag in {'Grid', 'StackPanel', 'DockPanel', 'WrapPanel'}
          and attr_key in {'Width', 'Height'}
          and val.isdigit()
      ):
        issues.append(
            f'[WARNING] Hardcoded {attr_key}="{val}" on layout panel <{tag}>'
            f' ({elem_name}). May break DPI scaling/resizing.'
        )

    # Check D: Empty Layout Containers
    if (
        tag in {'Grid', 'StackPanel', 'DockPanel', 'Canvas', 'Border'}
        and len(elem) == 0
    ):
      issues.append(
          f'[INFO] Empty container <{tag}> ({elem_name}) has no child elements.'
      )

  # 4. Post-Traversal Checks
  # Duplicate x:Name check
  for name, count in Counter(declared_names).items():
    if count > 1:
      issues.append(
          f"[ERROR] Duplicate x:Name '{name}' found {count} times. Must be"
          ' unique within XAML scope.'
      )

  # Missing Local StaticResource check (Note: excludes App.xaml global resources)
  for res_key, tag, elem_name in referenced_resources:
    if res_key not in defined_resources:
      issues.append(
          f"[INFO] Resource '{res_key}' used on <{tag}> ({elem_name}) is not"
          ' defined locally (ensure it exists in App.xaml/MergedDictionaries).'
      )

  return issues if issues else ['[OK] No WPF XAML issues detected!']


# --- Example Usage ---
if __name__ == '__main__':
  xaml_path = r'C:\Users\bramha\Downloads\MainWindow.xaml'  # Replace with your WPF XAML file
  for issue in analyze_wpf_xaml(xaml_path):
    print(issue)
