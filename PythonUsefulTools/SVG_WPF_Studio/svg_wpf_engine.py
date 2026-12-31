import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path


# ==========================================
# 1. MATRIX MATH & SVG TRANSFORM PARSER
# ==========================================
def mat_identity():
    # Affine 2D matrix: [a, b, c, d, e, f]
    # x' = a*x + c*y + e
    # y' = b*x + d*y + f
    return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mat_multiply(m1, m2):
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def apply_matrix_pt(m, x: float, y: float):
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def apply_matrix_vec(m, dx: float, dy: float):
    a, b, c, d, _, _ = m
    return (a * dx + c * dy, b * dx + d * dy)


def is_identity_matrix(m, tol=1e-6) -> bool:
    return (
        abs(m[0] - 1.0) < tol
        and abs(m[1]) < tol
        and abs(m[2]) < tol
        and abs(m[3] - 1.0) < tol
        and abs(m[4]) < tol
        and abs(m[5]) < tol
    )


def parse_transform_attr(transform_str: str):
    if not transform_str:
        return mat_identity()

    mat = mat_identity()
    pattern = re.compile(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)", re.IGNORECASE)

    for match in pattern.finditer(transform_str):
        func = match.group(1).lower()
        raw_args = [a for a in re.split(r"[\s,]+", match.group(2).strip()) if a]
        args = []
        for a in raw_args:
            try:
                args.append(float(a))
            except ValueError:
                pass

        m_op = mat_identity()
        if func == "matrix" and len(args) >= 6:
            m_op = (args[0], args[1], args[2], args[3], args[4], args[5])
        elif func == "translate" and len(args) >= 1:
            tx = args[0]
            ty = args[1] if len(args) >= 2 else 0.0
            m_op = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif func == "scale" and len(args) >= 1:
            sx = args[0]
            sy = args[1] if len(args) >= 2 else sx
            m_op = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif func == "rotate" and len(args) >= 1:
            angle = math.radians(args[0])
            cos_a = math.cos(angle)
            sin_a = math.sin(angle)
            if len(args) >= 3:
                cx, cy = args[1], args[2]
                t1 = (1.0, 0.0, 0.0, 1.0, cx, cy)
                r = (cos_a, sin_a, -sin_a, cos_a, 0.0, 0.0)
                t2 = (1.0, 0.0, 0.0, 1.0, -cx, -cy)
                m_op = mat_multiply(mat_multiply(t1, r), t2)
            else:
                m_op = (cos_a, sin_a, -sin_a, cos_a, 0.0, 0.0)
        elif func == "skewx" and len(args) >= 1:
            tan_a = math.tan(math.radians(args[0]))
            m_op = (1.0, 0.0, tan_a, 1.0, 0.0, 0.0)
        elif func == "skewy" and len(args) >= 1:
            tan_a = math.tan(math.radians(args[0]))
            m_op = (1.0, tan_a, 0.0, 1.0, 0.0, 0.0)

        mat = mat_multiply(mat, m_op)

    return mat


def _fmt(num: float) -> str:
    return f"{num:.4f}".rstrip("0").rstrip(".") or "0"


# ==========================================
# 2. AUTOMATIC PATH COORDINATE BAKER
# ==========================================
_TOKEN_RE = re.compile(r"[MmZzLlHhVvCcSsQqTtAa]|[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?")


def _transform_arc_params(rx, ry, x_rot_deg, large_arc, sweep, x0, y0, x1, y1, m):
    """Transforms an SVG elliptical arc under a 2D affine matrix using SVD-style conic decomposition."""
    if rx == 0 or ry == 0:
        nx, ny = apply_matrix_pt(m, x1, y1)
        return ("L", [_fmt(nx), _fmt(ny)])

    phi = math.radians(x_rot_deg)
    cos_p, sin_p = math.cos(phi), math.sin(phi)
    # Build ellipse axis vectors in local space and map through linear part of matrix
    ux, uy = apply_matrix_vec(m, rx * cos_p, rx * sin_p)
    vx, vy = apply_matrix_vec(m, -ry * sin_p, ry * cos_p)

    # Compute singular values of [u, v] -> new rx', ry', and rotation angle
    e = ux * ux + uy * uy
    f = ux * vx + uy * vy
    g = vx * vx + vy * vy

    trace = e + g
    det = e * g - f * f
    disc = math.sqrt(max(0.0, (e - g) ** 2 + 4.0 * f * f))

    new_rx = math.sqrt(max(0.0, (trace + disc) / 2.0))
    new_ry = math.sqrt(max(0.0, (trace - disc) / 2.0))

    if abs(f) < 1e-9 and e >= g:
        new_angle = 0.0
    elif abs(f) < 1e-9 and e < g:
        new_angle = 90.0
    else:
        new_angle = math.degrees(math.atan2(2.0 * f, e - g) / 2.0)

    # Flip sweep flag if matrix has negative determinant (reflection)
    mat_det = m[0] * m[3] - m[1] * m[2]
    new_sweep = (1 - sweep) if mat_det < 0 else sweep
    nx1, ny1 = apply_matrix_pt(m, x1, y1)

    return (
        "A",
        [
            _fmt(new_rx),
            _fmt(new_ry),
            _fmt(new_angle),
            str(int(large_arc)),
            str(int(new_sweep)),
            _fmt(nx1),
            _fmt(ny1),
        ],
    )


def bake_path_transform(d_str: str, m) -> str:
    """Bakes an affine matrix directly into SVG path coordinates so no <MatrixTransform> wrapper is needed."""
    if is_identity_matrix(m):
        return d_str

    tokens = _TOKEN_RE.findall(d_str)
    if not tokens:
        return d_str

    out = []
    idx = 0
    cmd = ""
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0

    def next_num() -> float:
        nonlocal idx
        val = float(tokens[idx])
        idx += 1
        return val

    def has_num() -> bool:
        return idx < len(tokens) and not tokens[idx].isalpha()

    while idx < len(tokens):
        if tokens[idx].isalpha():
            cmd = tokens[idx]
            idx += 1

        upper = cmd.upper()
        is_rel = cmd.islower()

        if upper == "M":
            first = True
            while has_num():
                x, y = next_num(), next_num()
                if is_rel:
                    x += cx
                    y += cy
                cx, cy = x, y
                if first:
                    sx, sy = cx, cy
                    tx, ty = apply_matrix_pt(m, cx, cy)
                    out.append(f"M {_fmt(tx)},{_fmt(ty)}")
                    first = False
                    cmd = "l" if is_rel else "L"
                else:
                    tx, ty = apply_matrix_pt(m, cx, cy)
                    out.append(f"L {_fmt(tx)},{_fmt(ty)}")

        elif upper == "L":
            while has_num():
                x, y = next_num(), next_num()
                if is_rel:
                    x += cx
                    y += cy
                cx, cy = x, y
                tx, ty = apply_matrix_pt(m, cx, cy)
                out.append(f"L {_fmt(tx)},{_fmt(ty)}")

        elif upper == "H":
            while has_num():
                x = next_num()
                if is_rel:
                    x += cx
                cx = x
                tx, ty = apply_matrix_pt(m, cx, cy)
                out.append(f"L {_fmt(tx)},{_fmt(ty)}")

        elif upper == "V":
            while has_num():
                y = next_num()
                if is_rel:
                    y += cy
                cy = y
                tx, ty = apply_matrix_pt(m, cx, cy)
                out.append(f"L {_fmt(tx)},{_fmt(ty)}")

        elif upper == "C":
            while has_num():
                x1, y1 = next_num(), next_num()
                x2, y2 = next_num(), next_num()
                x, y = next_num(), next_num()
                if is_rel:
                    x1 += cx; y1 += cy
                    x2 += cx; y2 += cy
                    x += cx; y += cy
                cx, cy = x, y
                tx1, ty1 = apply_matrix_pt(m, x1, y1)
                tx2, ty2 = apply_matrix_pt(m, x2, y2)
                tx, ty = apply_matrix_pt(m, cx, cy)
                out.append(f"C {_fmt(tx1)},{_fmt(ty1)} {_fmt(tx2)},{_fmt(ty2)} {_fmt(tx)},{_fmt(ty)}")

        elif upper == "S":
            while has_num():
                x2, y2 = next_num(), next_num()
                x, y = next_num(), next_num()
                if is_rel:
                    x2 += cx; y2 += cy
                    x += cx; y += cy
                cx, cy = x, y
                tx2, ty2 = apply_matrix_pt(m, x2, y2)
                tx, ty = apply_matrix_pt(m, cx, cy)
                out.append(f"S {_fmt(tx2)},{_fmt(ty2)} {_fmt(tx)},{_fmt(ty)}")

        elif upper == "Q":
            while has_num():
                x1, y1 = next_num(), next_num()
                x, y = next_num(), next_num()
                if is_rel:
                    x1 += cx; y1 += cy
                    x += cx; y += cy
                cx, cy = x, y
                tx1, ty1 = apply_matrix_pt(m, x1, y1)
                tx, ty = apply_matrix_pt(m, cx, cy)
                out.append(f"Q {_fmt(tx1)},{_fmt(ty1)} {_fmt(tx)},{_fmt(ty)}")

        elif upper == "T":
            while has_num():
                x, y = next_num(), next_num()
                if is_rel:
                    x += cx; y += cy
                cx, cy = x, y
                tx, ty = apply_matrix_pt(m, cx, cy)
                out.append(f"T {_fmt(tx)},{_fmt(ty)}")

        elif upper == "A":
            while has_num():
                rx, ry = next_num(), next_num()
                rot = next_num()
                large_arc = int(next_num())
                sweep = int(next_num())
                x, y = next_num(), next_num()
                if is_rel:
                    x += cx; y += cy
                c_out, args_out = _transform_arc_params(rx, ry, rot, large_arc, sweep, cx, cy, x, y, m)
                cx, cy = x, y
                out.append(f"{c_out} {' '.join(args_out)}")

        elif upper == "Z":
            cx, cy = sx, sy
            out.append("Z")
        else:
            idx += 1

    return " ".join(out)


# ==========================================
# 3. SVG COLOR & GRADIENT PARSER
# ==========================================
def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1].lower()


def parse_style_string(style_str: str) -> dict:
    props = {}
    if not style_str:
        return props
    for decl in style_str.split(";"):
        if ":" in decl:
            k, v = decl.split(":", 1)
            props[k.strip().lower()] = v.strip()
    return props


def normalize_wpf_color(color_val: str | None, opacity: float = 1.0) -> str | None:
    if not color_val:
        return None
    val = color_val.strip()
    if val.lower() in {"none", "transparent"}:
        return None
    if val.lower() == "currentcolor":
        val = "#000000"

    hex_color = val
    if re.fullmatch(r"#[0-9a-fA-F]{3}", val):
        hex_color = f"#{val[1]*2}{val[2]*2}{val[3]*2}".upper()
    elif re.fullmatch(r"#[0-9a-fA-F]{4}", val):
        r, g, b, a = val[1], val[2], val[3], val[4]
        hex_color = f"#{a*2}{r*2}{g*2}{b*2}".upper()
    elif re.fullmatch(r"#[0-9a-fA-F]{8}", val):
        rr, gg, bb, aa = val[1:3], val[3:5], val[5:7], val[7:9]
        hex_color = f"#{aa}{rr}{gg}{bb}".upper()
    else:
        rgb_match = re.fullmatch(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", val, re.IGNORECASE)
        if rgb_match:
            r, g, b = int(rgb_match.group(1)), int(rgb_match.group(2)), int(rgb_match.group(3))
            hex_color = f"#{r:02X}{g:02X}{b:02X}"

    # Apply stop-opacity / fill-opacity if < 1.0 and color is #RRGGBB
    if opacity < 0.999 and re.fullmatch(r"#[0-9a-fA-F]{6}", hex_color):
        alpha_byte = max(0, min(255, int(round(opacity * 255))))
        return f"#{alpha_byte:02X}{hex_color[1:]}".upper()

    return hex_color


def _parse_pct_or_float(val: str | None, default: float) -> float:
    if not val:
        return default
    s = val.strip()
    if s.endswith("%"):
        try:
            return float(s[:-1]) / 100.0
        except ValueError:
            return default
    try:
        return float(s)
    except ValueError:
        return default


def collect_gradients(root: ET.Element) -> dict:
    """Parses <linearGradient> and <radialGradient> definitions (including xlink:href inheritance)."""
    raw_grads = {}
    for el in root.iter():
        tag = _strip_ns(el.tag)
        if tag in {"lineargradient", "radialgradient"}:
            gid = el.attrib.get("id")
            if gid:
                raw_grads[gid] = el

    resolved_grads = {}
    for gid, el in raw_grads.items():
        # Follow href / xlink:href inheritance if present
        href = el.attrib.get("href") or el.attrib.get("{http://www.w3.org/1999/xlink}href", "")
        parent_el = raw_grads.get(href.lstrip("#")) if href.startswith("#") else None

        tag = _strip_ns(el.tag)
        stops_source = list(el) if len(list(el)) > 0 else (list(parent_el) if parent_el is not None else [])
        stops = []
        for s in stops_source:
            if _strip_ns(s.tag) == "stop":
                st_style = parse_style_string(s.attrib.get("style", ""))
                offset = _parse_pct_or_float(s.attrib.get("offset"), 0.0)
                raw_col = st_style.get("stop-color") or s.attrib.get("stop-color") or "#000000"
                raw_op = float(st_style.get("stop-opacity") or s.attrib.get("stop-opacity") or 1.0)
                wpf_col = normalize_wpf_color(raw_col, raw_op) or "#000000"
                stops.append((offset, wpf_col))

        if not stops:
            continue

        if tag == "lineargradient":
            x1 = _parse_pct_or_float(el.attrib.get("x1"), 0.0)
            y1 = _parse_pct_or_float(el.attrib.get("y1"), 0.0)
            x2 = _parse_pct_or_float(el.attrib.get("x2"), 1.0)
            y2 = _parse_pct_or_float(el.attrib.get("y2"), 0.0)
            resolved_grads[gid] = {
                "type": "linear",
                "start": f"{_fmt(x1)},{_fmt(y1)}",
                "end": f"{_fmt(x2)},{_fmt(y2)}",
                "stops": stops,
            }
        else:
            cx = _parse_pct_or_float(el.attrib.get("cx"), 0.5)
            cy = _parse_pct_or_float(el.attrib.get("cy"), 0.5)
            fx = _parse_pct_or_float(el.attrib.get("fx"), cx)
            fy = _parse_pct_or_float(el.attrib.get("fy"), cy)
            r = _parse_pct_or_float(el.attrib.get("r"), 0.5)
            resolved_grads[gid] = {
                "type": "radial",
                "center": f"{_fmt(cx)},{_fmt(cy)}",
                "origin": f"{_fmt(fx)},{_fmt(fy)}",
                "radius": _fmt(r),
                "stops": stops,
            }

    return resolved_grads
