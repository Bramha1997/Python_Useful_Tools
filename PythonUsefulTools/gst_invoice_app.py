import os
import io
import sys
import html
import json
import base64
import threading
import subprocess
import urllib.parse
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from datetime import date
from pathlib import Path
from typing import List, Optional, Dict

from pydantic import BaseModel, Field, field_validator, ValidationError
import openpyxl
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

INDIAN_STATES = [
    "01-Jammu & Kashmir", "02-Himachal Pradesh", "03-Punjab", "04-Chandigarh",
    "05-Uttarakhand", "06-Haryana", "07-Delhi", "08-Rajasthan", "09-Uttar Pradesh",
    "10-Bihar", "11-Sikkim", "12-Arunachal Pradesh", "13-Nagaland", "14-Manipur",
    "15-Mizoram", "16-Tripura", "17-Meghalaya", "18-Assam", "19-West Bengal",
    "20-Jharkhand", "21-Odisha", "22-Chhattisgarh", "23-Madhya Pradesh",
    "24-Gujarat", "26-Dadra & Nagar Haveli and Daman & Diu", "27-Maharashtra",
    "29-Karnataka", "30-Goa", "31-Lakshadweep", "32-Kerala", "33-Tamil Nadu",
    "34-Puducherry", "35-Andaman & Nicobar Islands", "36-Telangana",
    "37-Andhra Pradesh", "38-Ladakh"
]

CONFIG_FILE = Path("vendor_profile.json")
CUSTOMERS_FILE = Path("saved_customers.json")
PRODUCTS_FILE = Path("saved_products.json")
OUTPUT_DIR = Path("GST_Invoices")
EXCEL_FILE = OUTPUT_DIR / "GST_Sales_Register.xlsx"


def get_indian_fy(today: Optional[date] = None) -> str:
    """Returns Indian Financial Year string like '26-27' (April 1 to March 31)."""
    today = today or date.today()
    start_year = today.year if today.month >= 4 else today.year - 1
    end_year = (start_year + 1) % 100
    return f"{start_year % 100:02d}-{end_year:02d}"


def format_inr(amount: float) -> str:
    sign = "-" if amount < 0 else ""
    amt = abs(amount)
    whole, dec = f"{amt:.2f}".split(".")
    if len(whole) > 3:
        last3 = whole[-3:]
        rest = whole[:-3]
        parts = []
        while len(rest) > 2:
            parts.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            parts.append(rest)
        whole = ",".join(reversed(parts)) + "," + last3
    return f"{sign}₹{whole}.{dec}"


def number_to_inr_words(amount: float) -> str:
    ones = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine",
            "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen",
            "Seventeen", "Eighteen", "Nineteen"]
    tens = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]

    def two_digits(n: int) -> str:
        if n < 20:
            return ones[n]
        return f"{tens[n // 10]} {ones[n % 10]}".strip()

    def convert_int(n: int) -> str:
        if n == 0:
            return "Zero"
        parts = []
        crore = n // 10000000
        n %= 10000000
        lakh = n // 100000
        n %= 100000
        thousand = n // 1000
        n %= 1000
        hundred = n // 100
        rem = n % 100

        if crore:
            parts.append(f"{convert_int(crore)} Crore")
        if lakh:
            parts.append(f"{two_digits(lakh)} Lakh")
        if thousand:
            parts.append(f"{two_digits(thousand)} Thousand")
        if hundred:
            parts.append(f"{ones[hundred]} Hundred")
        if rem:
            parts.append(two_digits(rem))
        return " ".join(parts)

    rupees = int(amount)
    paise = int(round((amount - rupees) * 100))
    if paise == 100:
        rupees += 1
        paise = 0
    if paise > 0:
        return f"Rupees {convert_int(rupees)} and {two_digits(paise)} Paise Only"
    return f"Rupees {convert_int(rupees)} Only"


class PureQR:
    """Pure-Python QR Code generator (Versions 1-6, Byte Mode, ECC-L) using Pillow."""
    VERSIONS = [
        (1, 21, 17, 7, []),
        (2, 25, 32, 10, [6, 18]),
        (3, 29, 53, 15, [6, 22]),
        (4, 33, 78, 20, [6, 26]),
        (5, 37, 106, 26, [6, 30]),
        (6, 41, 134, 36, [6, 34]),
    ]

    @staticmethod
    def _gf_mul(x: int, y: int) -> int:
        r = 0
        while y:
            if y & 1:
                r ^= x
            x <<= 1
            if x & 0x100:
                x ^= 0x11D
            y >>= 1
        return r

    @classmethod
    def _rs_gen_poly(cls, degree: int) -> List[int]:
        poly = [1]
        for i in range(degree):
            new_poly = [0] * (len(poly) + 1)
            root = 1
            for _ in range(i):
                root = cls._gf_mul(root, 2)
            for j, c in enumerate(poly):
                new_poly[j] ^= c
                new_poly[j + 1] ^= cls._gf_mul(c, root)
            poly = new_poly
        return poly

    @classmethod
    def _rs_encode(cls, data: List[int], ecc_len: int) -> List[int]:
        gen = cls._rs_gen_poly(ecc_len)
        res = list(data) + [0] * ecc_len
        for i in range(len(data)):
            coef = res[i]
            if coef != 0:
                for j in range(1, len(gen)):
                    res[i + j] ^= cls._gf_mul(gen[j], coef)
        return res[len(data):]

    @classmethod
    def make_qr_image(cls, text: str, box_size: int = 5, border: int = 2) -> Image.Image:
        raw = text.encode("utf-8")
        chosen = None
        for ver, size, cap, ecc, align in cls.VERSIONS:
            if len(raw) <= cap:
                chosen = (ver, size, cap, ecc, align)
                break
        if chosen is None:
            raise ValueError("UPI string too long for QR encoder.")

        ver, size, cap, ecc_len, align_coords = chosen
        bits = [0, 1, 0, 0]
        for i in range(7, -1, -1):
            bits.append((len(raw) >> i) & 1)
        for b in raw:
            for i in range(7, -1, -1):
                bits.append((b >> i) & 1)
        bits.extend([0] * min(4, (cap + 2) * 8 - len(bits)))
        while len(bits) % 8 != 0:
            bits.append(0)
        codewords = []
        for i in range(0, len(bits), 8):
            val = 0
            for b in bits[i:i + 8]:
                val = (val << 1) | b
            codewords.append(val)
        pad_bytes = [0xEC, 0x11]
        idx = 0
        total_data_cw = cap + 2
        while len(codewords) < total_data_cw:
            codewords.append(pad_bytes[idx % 2])
            idx += 1

        ecc_cw = cls._rs_encode(codewords, ecc_len)
        all_cw = codewords + ecc_cw
        stream = []
        for cw in all_cw:
            for i in range(7, -1, -1):
                stream.append((cw >> i) & 1)

        grid = [[None] * size for _ in range(size)]
        reserved = [[False] * size for _ in range(size)]

        def set_func(r: int, c: int, val: int):
            if 0 <= r < size and 0 <= c < size:
                grid[r][c] = val
                reserved[r][c] = True

        def add_finder(r0: int, c0: int):
            for dr in range(-1, 8):
                for dc in range(-1, 8):
                    r, c = r0 + dr, c0 + dc
                    if 0 <= r < size and 0 <= c < size:
                        if 0 <= dr <= 6 and 0 <= dc <= 6:
                            v = 1 if (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)) else 0
                        else:
                            v = 0
                        set_func(r, c, v)

        add_finder(0, 0)
        add_finder(0, size - 7)
        add_finder(size - 7, 0)

        for ac in align_coords:
            for ar in align_coords:
                if reserved[ar][ac]:
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        v = 1 if (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)) else 0
                        set_func(ar + dr, ac + dc, v)

        for i in range(8, size - 8):
            set_func(6, i, 1 if i % 2 == 0 else 0)
            set_func(i, 6, 1 if i % 2 == 0 else 0)

        set_func(size - 8, 8, 1)

        for i in range(9):
            if i != 6:
                reserved[8][i] = True
                reserved[i][8] = True
        for i in range(8):
            reserved[8][size - 1 - i] = True
            reserved[size - 1 - i][8] = True

        bit_idx = 0
        upward = True
        col = size - 1
        while col > 0:
            if col == 6:
                col -= 1
            rows = range(size - 1, -1, -1) if upward else range(size)
            for row in rows:
                for dc in (0, -1):
                    c = col + dc
                    if not reserved[row][c]:
                        bit = stream[bit_idx] if bit_idx < len(stream) else 0
                        bit_idx += 1
                        if (row + c) % 2 == 0:
                            bit ^= 1
                        grid[row][c] = bit
            upward = not upward
            col -= 2

        fmt_bits = [1, 1, 1, 0, 1, 1, 1, 1, 1, 0, 0, 0, 1, 0, 0]
        for i in range(6):
            grid[8][i] = fmt_bits[i]
        grid[8][7] = fmt_bits[6]
        grid[8][8] = fmt_bits[7]
        grid[7][8] = fmt_bits[8]
        for i in range(6):
            grid[5 - i][8] = fmt_bits[9 + i]

        for i in range(7):
            grid[size - 1 - i][8] = fmt_bits[i]
        for i in range(8):
            grid[8][size - 8 + i] = fmt_bits[7 + i]

        img_dim = (size + 2 * border) * box_size
        img = Image.new("RGB", (img_dim, img_dim), "white")
        draw = ImageDraw.Draw(img)
        for r in range(size):
            for c in range(size):
                if grid[r][c] == 1:
                    x0 = (c + border) * box_size
                    y0 = (r + border) * box_size
                    draw.rectangle([x0, y0, x0 + box_size - 1, y0 + box_size - 1], fill="black")
        return img

class LineItem(BaseModel):
    description: str = Field(..., min_length=1)
    hsn_sac: str = ""  # Optional for B2C / unregistered small vendors
    quantity: float = Field(..., gt=0)
    unit: str = Field("Nos", min_length=1)
    rate: float = Field(..., ge=0)
    discount_pct: float = Field(0.0, ge=0, le=100)
    gst_rate: float = Field(0.0, ge=0, le=28)

    @property
    def gross_amount(self) -> float:
        return round(self.quantity * self.rate, 2)

    @property
    def discount_amount(self) -> float:
        return round(self.gross_amount * (self.discount_pct / 100), 2)

    @property
    def taxable_value(self) -> float:
        return round(self.gross_amount - self.discount_amount, 2)

    @property
    def tax_amount(self) -> float:
        return round(self.taxable_value * (self.gst_rate / 100), 2)

    @property
    def total(self) -> float:
        return round(self.taxable_value + self.tax_amount, 2)


class GSTInvoice(BaseModel):
    scheme_type: str = "Regular GST"  # "Regular GST", "Composition Scheme", or "Unregistered Retail"
    seller_name: str = Field(..., min_length=1)
    seller_gstin: str = ""  # Optional so unregistered small vendors can bill smoothly
    seller_address: str = Field(..., min_length=1)
    seller_state: str
    seller_phone: str = ""
    seller_upi: str = ""
    bank_details: str = ""
    logo_path: Optional[str] = None

    invoice_number: str = Field(..., min_length=1)
    invoice_date: str
    reverse_charge: str = "No"
    auto_round_off: bool = True
    overall_discount_pct: float = Field(0.0, ge=0, le=100)

    buyer_name: str = Field(..., min_length=1)
    buyer_gstin: str = ""
    buyer_address: str = ""
    place_of_supply: str

    items: List[LineItem] = Field(..., min_length=1)

    @field_validator("seller_gstin", "buyer_gstin")
    @classmethod
    def check_gstin(cls, v: str) -> str:
        v = v.strip().upper()
        if v and len(v) != 15:
            raise ValueError("GSTIN must be exactly 15 characters if provided (leave blank if unregistered).")
        return v

    @property
    def is_unregistered_seller(self) -> bool:
        return len(self.seller_gstin.strip()) == 0 or self.scheme_type == "Unregistered Retail"

    @property
    def is_composition(self) -> bool:
        return not self.is_unregistered_seller and self.scheme_type == "Composition Scheme"

    @property
    def is_tax_invoice(self) -> bool:
        return not self.is_unregistered_seller and not self.is_composition

    @property
    def is_intra_state(self) -> bool:
        return self.seller_state == self.place_of_supply

    @property
    def total_taxable(self) -> float:
        return round(sum(i.taxable_value for i in self.items), 2)

    @property
    def total_tax(self) -> float:
        if not self.is_tax_invoice:
            return 0.0
        return round(sum(i.tax_amount for i in self.items), 2)

    @property
    def cgst(self) -> float:
        if not self.is_tax_invoice or not self.is_intra_state:
            return 0.0
        return round(self.total_tax / 2, 2)

    @property
    def sgst(self) -> float:
        if not self.is_tax_invoice or not self.is_intra_state:
            return 0.0
        return round(self.total_tax - self.cgst, 2)

    @property
    def igst(self) -> float:
        if not self.is_tax_invoice or self.is_intra_state:
            return 0.0
        return self.total_tax

    @property
    def overall_discount_amount(self) -> float:
        base_total = round(self.total_taxable + self.total_tax, 2)
        return round(base_total * (self.overall_discount_pct / 100), 2)

    @property
    def pre_round_total(self) -> float:
        return max(0.0, round(self.total_taxable + self.total_tax - self.overall_discount_amount, 2))

    @property
    def round_off_amount(self) -> float:
        if not self.auto_round_off:
            return 0.0
        return round(round(self.pre_round_total) - self.pre_round_total, 2)

    @property
    def grand_total(self) -> float:
        return round(self.pre_round_total + self.round_off_amount, 2)
        

# --- Image & QR Helpers ---
def image_to_base64_png(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def get_logo_html(logo_path: Optional[str]) -> str:
    if not logo_path or not Path(logo_path).exists():
        return ""
    try:
        with Image.open(logo_path) as img:
            img.thumbnail((150, 70))
            b64 = image_to_base64_png(img)
            return f'<img src="data:image/png;base64,{b64}" style="max-height:60px; margin-bottom:5px;"/><br>'
    except Exception:
        return ""


def get_upi_qr_html(inv: GSTInvoice) -> str:
    if not inv.seller_upi or "@" not in inv.seller_upi:
        return ""
    try:
        params = {
            "pa": inv.seller_upi.strip(),
            "pn": inv.seller_name[:25],
            "am": f"{inv.grand_total:.2f}",
            "cu": "INR",
            "tn": f"Inv {inv.invoice_number}"[:25],
        }
        upi_uri = f"upi://pay?{urllib.parse.urlencode(params)}"
        qr_img = PureQR.make_qr_image(upi_uri, box_size=4, border=2)
        b64 = image_to_base64_png(qr_img)
        safe_upi = html.escape(inv.seller_upi)
        return f"""
        <div style="text-align:center; padding:6px;">
            <img src="data:image/png;base64,{b64}" style="width:105px; height:105px;"/><br>
            <span style="font-size:10px; font-weight:bold;">Scan to Pay {format_inr(inv.grand_total)}</span><br>
            <span style="font-size:9px; color:#555;">UPI: {safe_upi}</span>
        </div>
        """
    except Exception:
        return ""


# --- PDF & Excel Exporters ---
def generate_gst_pdf(inv: GSTInvoice, pdf_path: Path):
    logo_html = get_logo_html(inv.logo_path)
    qr_html = get_upi_qr_html(inv)

    if inv.is_unregistered_seller:
        doc_title = "RETAIL INVOICE / BILL OF SUPPLY"
        banner_html = ""
    elif inv.is_composition:
        doc_title = "BILL OF SUPPLY"
        banner_html = (
            '<div style="background:#fff8dc; border-bottom:1px solid #444; text-align:center; '
            'font-size:10.5px; padding:4px; font-weight:bold;">'
            'Composition taxable person, not eligible to collect tax on supplies</div>'
        )
    else:
        doc_title = "TAX INVOICE"
        banner_html = ""

    rows_html = ""
    for idx, item in enumerate(inv.items, start=1):
        desc_safe = html.escape(item.description)
        hsn_safe = html.escape(item.hsn_sac or "-")
        unit_safe = html.escape(item.unit)
        disc_str = f"{item.discount_pct:.0f}%" if item.discount_pct > 0 else "-"

        if not inv.is_tax_invoice:
            rows_html += f"""
            <tr>
                <td style="text-align:center;">{idx}</td>
                <td>{desc_safe}</td>
                <td style="text-align:center;">{hsn_safe}</td>
                <td style="text-align:right;">{item.quantity} {unit_safe}</td>
                <td style="text-align:right;">{format_inr(item.rate)}</td>
                <td style="text-align:center;">{disc_str}</td>
                <td style="text-align:right;">{format_inr(item.taxable_value)}</td>
            </tr>
            """
        else:
            rows_html += f"""
            <tr>
                <td style="text-align:center;">{idx}</td>
                <td>{desc_safe}</td>
                <td style="text-align:center;">{hsn_safe}</td>
                <td style="text-align:right;">{item.quantity} {unit_safe}</td>
                <td style="text-align:right;">{format_inr(item.rate)}</td>
                <td style="text-align:center;">{disc_str}</td>
                <td style="text-align:right;">{format_inr(item.taxable_value)}</td>
                <td style="text-align:center;">{item.gst_rate:.0f}%</td>
                <td style="text-align:right;">{format_inr(item.total)}</td>
            </tr>
            """

    if not inv.is_tax_invoice:
        table_head = """
        <tr>
            <th style="width:5%;">#</th>
            <th style="width:39%;">Item Description</th>
            <th style="width:11%;">HSN/SAC</th>
            <th style="width:12%;">Qty</th>
            <th style="width:12%;">Rate</th>
            <th style="width:7%;">Disc</th>
            <th style="width:14%;">Amount</th>
        </tr>
        """
        tax_rows = ""
        supply_line = ""
    else:
        table_head = """
        <tr>
            <th style="width:4%;">#</th>
            <th style="width:30%;">Item Description</th>
            <th style="width:9%;">HSN/SAC</th>
            <th style="width:10%;">Qty</th>
            <th style="width:11%;">Rate</th>
            <th style="width:6%;">Disc</th>
            <th style="width:12%;">Taxable Val</th>
            <th style="width:6%;">GST</th>
            <th style="width:12%;">Total</th>
        </tr>
        """
        if inv.is_intra_state:
            tax_rows = f"""
            <tr><td>CGST</td><td style="text-align:right;">{format_inr(inv.cgst)}</td></tr>
            <tr><td>SGST</td><td style="text-align:right;">{format_inr(inv.sgst)}</td></tr>
            """
            supply_line = "<strong>Supply Type:</strong> Intra-State (CGST + SGST)<br>"
        else:
            tax_rows = f"""
            <tr><td>IGST</td><td style="text-align:right;">{format_inr(inv.igst)}</td></tr>
            """
            supply_line = "<strong>Supply Type:</strong> Inter-State (IGST)<br>"

    round_row = ""
    if inv.auto_round_off and inv.round_off_amount != 0:
        round_row = f'<tr><td>Round Off</td><td style="text-align:right;">{format_inr(inv.round_off_amount)}</td></tr>'

    s_name = html.escape(inv.seller_name)
    s_addr = html.escape(inv.seller_address)
    s_gstin = html.escape(inv.seller_gstin) if inv.seller_gstin else "Unregistered"
    s_state = html.escape(inv.seller_state)
    s_phone = html.escape(inv.seller_phone)
    inv_no = html.escape(inv.invoice_number)
    inv_dt = html.escape(inv.invoice_date)
    pos = html.escape(inv.place_of_supply)
    b_name = html.escape(inv.buyer_name)
    b_addr = html.escape(inv.buyer_address) if inv.buyer_address else "Address not provided"
    b_gstin = html.escape(inv.buyer_gstin) if inv.buyer_gstin else "Unregistered (B2C)"
    bank_html = html.escape(inv.bank_details).replace("\n", "<br>") if inv.bank_details else "N/A"
    
    discount_row = ""
    if inv.overall_discount_pct > 0:
        discount_row = (
            f'<tr><td>Overall Discount ({inv.overall_discount_pct:g}%)</td>'
            f'<td style="text-align:right;">- {format_inr(inv.overall_discount_amount)}</td></tr>'
        )

    round_row = ""
    if inv.auto_round_off and inv.round_off_amount != 0:
        round_row = f'<tr><td>Round Off</td><td style="text-align:right;">{format_inr(inv.round_off_amount)}</td></tr>'
    
    html_doc = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <style>
            body {{ font-family: 'Segoe UI', Arial, sans-serif; font-size: 11.5px; color: #222; margin: 24px; }}
            .box {{ border: 1px solid #444; }}
            .header-title {{ background: #1e3a5f; color: #fff; text-align: center; font-size: 15px; font-weight: bold; padding: 6px; letter-spacing: 1px; }}
            .grid-2 {{ display: flex; border-bottom: 1px solid #444; }}
            .col {{ width: 50%; padding: 9px; box-sizing: border-box; }}
            .col-left {{ border-right: 1px solid #444; }}
            table {{ width: 100%; border-collapse: collapse; }}
            th {{ background: #f0f4f8; border-bottom: 1px solid #444; border-right: 1px solid #ccc; padding: 6px 4px; font-size: 10.5px; }}
            td {{ border-bottom: 1px solid #ddd; border-right: 1px solid #eee; padding: 6px 4px; }}
            .summary-wrap {{ display: flex; border-top: 1px solid #444; }}
            .words-box {{ width: 58%; padding: 9px; border-right: 1px solid #444; }}
            .totals-box {{ width: 42%; }}
            .totals-box table td {{ border-bottom: 1px solid #ddd; padding: 6px 9px; }}
            .grand-row {{ background: #f0f4f8; font-weight: bold; font-size: 13px; }}
            .footer {{ display: flex; justify-content: space-between; align-items: flex-end; padding: 10px; border-top: 1px solid #444; }}
        </style>
    </head>
    <body>
        <div class="box">
            <div class="header-title">{doc_title}</div>
            {banner_html}
            <div class="grid-2">
                <div class="col col-left">
                    {logo_html}
                    <strong style="font-size:14px;">{s_name}</strong><br>
                    {s_addr}<br>
                    <strong>GSTIN:</strong> {s_gstin}<br>
                    <strong>State:</strong> {s_state}<br>
                    {f"<strong>Phone:</strong> {s_phone}" if s_phone else ""}
                </div>
                <div class="col">
                    <strong>Invoice No:</strong> {inv_no}<br>
                    <strong>Invoice Date:</strong> {inv_dt}<br>
                    <strong>Place of Supply:</strong> {pos}<br>
                    {"<strong>Reverse Charge:</strong> " + inv.reverse_charge + "<br>" if inv.is_tax_invoice else ""}
                    {supply_line}
                </div>
            </div>

            <div class="grid-2">
                <div class="col col-left">
                    <strong>Billed To (Recipient):</strong><br>
                    <strong>{b_name}</strong><br>
                    {b_addr}<br>
                    <strong>GSTIN:</strong> {b_gstin}
                </div>
                <div class="col" style="display:flex; justify-content:space-between; align-items:center;">
                    <div>
                        <strong>Bank Details:</strong><br>
                        {bank_html}
                    </div>
                    {qr_html}
                </div>
            </div>

            <table>
                <thead>{table_head}</thead>
                <tbody>{rows_html}</tbody>
            </table>

            <div class="summary-wrap">
                <div class="words-box">
                    <strong>Total Amount in Words:</strong><br>
                    <em>{number_to_inr_words(inv.grand_total)}</em><br><br>
                    <span style="font-size:10px; color:#555;">
                        <strong>Declaration:</strong> We declare that this invoice shows the actual price of the goods/services described and that all particulars are true and correct.
                    </span>
                </div>
                <div class="totals-box">
                    <table>
                        <tr><td>{"Total Value" if not inv.is_tax_invoice else "Taxable Value"}</td><td style="text-align:right;">{format_inr(inv.total_taxable)}</td></tr>
                        {tax_rows}
                        {discount_row}
                        {round_row}
                        <tr class="grand-row"><td>Grand Total</td><td style="text-align:right;">{format_inr(inv.grand_total)}</td></tr>
                    </table>
                </div>
            </div>

            <div class="footer">
                <div style="font-size:10px; color:#555;">Customer Signature</div>
                <div style="text-align:right;">
                    <strong>For {s_name}</strong><br><br><br>
                    <span style="font-size:10px;">Authorised Signatory</span>
                </div>
            </div>
            
            <div style="text-align:center; padding:8px; border-top:1px dashed #888; font-weight:bold; color:#1e3a5f; font-size:12px;">
                Thank you for your business! Visit again!
            </div>
        </div>
    </body>
    </html>
    """

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(html_doc)
        page.pdf(path=str(pdf_path), format="A4", print_background=True)
        browser.close()


def log_to_gst_register(inv: GSTInvoice, excel_path: Path):
    if excel_path.exists():
        wb = openpyxl.load_workbook(excel_path)
        ws = wb.active
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "GSTR1_Sales"
        ws.append([
            "Invoice No", "Date", "Mode", "Buyer Name", "Buyer GSTIN",
            "Place of Supply", "Type", "Taxable Value", "CGST", "SGST",
            "IGST", "Discount", "Round Off", "Grand Total"
        ])

    ws.append([
        inv.invoice_number,
        inv.invoice_date,
        inv.scheme_type,
        inv.buyer_name,
        inv.buyer_gstin or "B2C",
        inv.place_of_supply,
        "B2B" if inv.buyer_gstin else "B2C",
        inv.total_taxable,
        inv.cgst,
        inv.sgst,
        inv.igst,
        inv.overall_discount_amount,
        inv.round_off_amount,
        inv.grand_total,
    ])
    wb.save(excel_path)

def open_file_default_app(filepath: Path):
    """Opens the generated PDF in the OS default viewer for immediate viewing/printing."""
    if not filepath.exists():
        messagebox.showwarning("File Not Found", f"Could not find {filepath}")
        return
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(filepath))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(filepath)])
        else:
            subprocess.Popen(["xdg-open", str(filepath)])
    except Exception as e:
        messagebox.showerror("Open Error", f"Could not open PDF automatically:\n{e}")


class VendorInvoiceApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Indian Small Vendor Invoice Generator (GST / Composition / Retail)")
        self.root.geometry("940x760")
        self.items: List[LineItem] = []
        self.logo_path: Optional[str] = None
        self.last_pdf_path: Optional[Path] = None

        self.customers: Dict[str, dict] = self._load_json(CUSTOMERS_FILE)
        self.products: Dict[str, dict] = self._load_json(PRODUCTS_FILE)

        notebook = ttk.Notebook(root)
        notebook.pack(fill="both", expand=True, padx=10, pady=10)

        self.tab_invoice = ttk.Frame(notebook, padding=10)
        self.tab_profile = ttk.Frame(notebook, padding=15)
        self.tab_catalog = ttk.Frame(notebook, padding=15)

        notebook.add(self.tab_invoice, text="1. Create Invoice")
        notebook.add(self.tab_profile, text="2. My Shop / GST Profile")
        notebook.add(self.tab_catalog, text="3. Saved Customers & Items")

        self.build_profile_tab()
        self.build_invoice_tab()
        self.build_catalog_tab()

        self.load_profile()
        self.refresh_dropdowns()
        self.refresh_next_invoice_number()
        self.update_live_totals()

    @staticmethod
    def _load_json(path: Path) -> dict:
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    @staticmethod
    def _save_json(path: Path, data: dict):
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        
    def on_home_state_change(self, _event=None):
        self.b_state.set(self.p_state.get())
        self.update_live_totals()

    # --- TAB 2: Shop Profile ---
    def build_profile_tab(self):
        f = self.tab_profile
        ttk.Label(f, text="Registration Type:*").grid(row=0, column=0, sticky="w", pady=5)
        self.p_scheme = ttk.Combobox(
            f, values=["Regular GST", "Composition Scheme", "Unregistered Retail"], width=28, state="readonly"
        )
        self.p_scheme.set("Regular GST")
        self.p_scheme.grid(row=0, column=1, sticky="w", pady=5)

        ttk.Label(f, text="Shop / Business Name:*").grid(row=1, column=0, sticky="w", pady=5)
        self.p_name = ttk.Entry(f, width=45)
        self.p_name.grid(row=1, column=1, sticky="w", pady=5)

        ttk.Label(f, text="15-Digit GSTIN (Blank if Unregistered):").grid(row=2, column=0, sticky="w", pady=5)
        self.p_gstin = ttk.Entry(f, width=25)
        self.p_gstin.grid(row=2, column=1, sticky="w", pady=5)

        ttk.Label(f, text="Your Home State:*").grid(row=3, column=0, sticky="w", pady=5)
        self.p_state = ttk.Combobox(f, values=INDIAN_STATES, width=32, state="readonly")
        self.p_state.set("29-Karnataka")
        self.p_state.grid(row=3, column=1, sticky="w", pady=5)
        self.p_state.bind("<<ComboboxSelected>>", self.on_home_state_change)
        
        ttk.Label(f, text="Shop Address:*").grid(row=4, column=0, sticky="w", pady=5)
        self.p_addr = ttk.Entry(f, width=55)
        self.p_addr.grid(row=4, column=1, sticky="w", pady=5)

        ttk.Label(f, text="Phone Number:").grid(row=5, column=0, sticky="w", pady=5)
        self.p_phone = ttk.Entry(f, width=30)
        self.p_phone.grid(row=5, column=1, sticky="w", pady=5)

        ttk.Label(f, text="Merchant UPI ID (for QR Code):").grid(row=6, column=0, sticky="w", pady=5)
        self.p_upi = ttk.Entry(f, width=35)
        self.p_upi.grid(row=6, column=1, sticky="w", pady=5)
        ttk.Label(f, text="(e.g., myshop@okicici — prints payment QR on PDF)", foreground="#555").grid(
            row=6, column=2, sticky="w", padx=5
        )

        ttk.Label(f, text="Bank Name, A/c No & IFSC:").grid(row=7, column=0, sticky="nw", pady=5)
        self.p_bank = tk.Text(f, width=45, height=3)
        self.p_bank.grid(row=7, column=1, sticky="w", pady=5)

        ttk.Button(f, text="Select Shop Logo (PNG/JPG)", command=self.pick_logo).grid(row=8, column=0, sticky="w", pady=8)
        self.lbl_logo = ttk.Label(f, text="No logo selected")
        self.lbl_logo.grid(row=8, column=1, sticky="w", pady=8)

        ttk.Button(f, text="Save Shop Profile", command=self.save_profile).grid(row=9, column=1, sticky="w", pady=12)

    # --- TAB 1: Create Invoice ---
    def build_invoice_tab(self):
        f = self.tab_invoice

        top = ttk.LabelFrame(f, text="Invoice & Customer Details", padding=8)
        top.pack(fill="x", pady=3)

        ttk.Label(top, text="Invoice Mode:").grid(row=0, column=0, sticky="w", pady=3)
        self.inv_scheme = ttk.Combobox(
            top, values=["Regular GST", "Composition Scheme", "Unregistered Retail"], width=22, state="readonly"
        )
        self.inv_scheme.set("Regular GST")
        self.inv_scheme.grid(row=0, column=1, sticky="w", padx=5)
        self.inv_scheme.bind("<<ComboboxSelected>>", self.on_scheme_change)

        ttk.Label(top, text="Select Saved Buyer:").grid(row=0, column=2, sticky="w", pady=3)
        self.saved_cust_cb = ttk.Combobox(top, width=26, state="readonly")
        self.saved_cust_cb.grid(row=0, column=3, sticky="w", padx=5)
        self.saved_cust_cb.bind("<<ComboboxSelected>>", self.fill_selected_customer)

        ttk.Label(top, text="Invoice No:*").grid(row=1, column=0, sticky="w", pady=3)
        self.inv_no = ttk.Entry(top, width=22)
        self.inv_no.grid(row=1, column=1, sticky="w", padx=5)

        ttk.Label(top, text="Date:*").grid(row=1, column=2, sticky="w", pady=3)
        self.inv_date = ttk.Entry(top, width=16)
        self.inv_date.insert(0, date.today().strftime("%d-%m-%Y"))
        self.inv_date.grid(row=1, column=3, sticky="w", padx=5)

        ttk.Label(top, text="Buyer Name:*").grid(row=2, column=0, sticky="w", pady=3)
        self.b_name = ttk.Entry(top, width=28)
        self.b_name.grid(row=2, column=1, sticky="w", padx=5)

        ttk.Label(top, text="Buyer GSTIN (Optional):").grid(row=2, column=2, sticky="w", pady=3)
        self.b_gstin = ttk.Entry(top, width=22)
        self.b_gstin.grid(row=2, column=3, sticky="w", padx=5)

        ttk.Label(top, text="Place of Supply:*").grid(row=3, column=0, sticky="w", pady=3)
        self.b_state = ttk.Combobox(top, values=INDIAN_STATES, width=28, state="readonly")
        self.b_state.set("29-Karnataka")
        self.b_state.grid(row=3, column=1, sticky="w", padx=5)
        self.b_state.bind("<<ComboboxSelected>>", lambda _e: self.update_live_totals())

        ttk.Label(top, text="Buyer Address:").grid(row=3, column=2, sticky="w", pady=3)
        self.b_addr = ttk.Entry(top, width=30)
        self.b_addr.grid(row=3, column=3, sticky="w", padx=5)

        ttk.Button(top, text="Save Buyer", command=self.quick_save_customer).grid(row=3, column=4, padx=5)

        # Item Entry Row
        item_box = ttk.LabelFrame(f, text="Add Goods / Services", padding=8)
        item_box.pack(fill="x", pady=5)

        quick_row = ttk.Frame(item_box)
        quick_row.grid(row=0, column=0, columnspan=9, sticky="w", pady=(0, 6))
        ttk.Label(quick_row, text="Quick-Fill Saved Item:").pack(side="left", padx=(0, 5))
        self.saved_prod_cb = ttk.Combobox(quick_row, width=34, state="readonly")
        self.saved_prod_cb.pack(side="left", padx=4)
        self.saved_prod_cb.bind("<<ComboboxSelected>>", self.fill_selected_product)
        ttk.Button(quick_row, text="Save Current Item to Catalog", command=self.quick_save_product).pack(side="left", padx=8)

        headers = ["Item Description*", "HSN/SAC", "Qty*", "Unit", "Rate (₹)*", "Disc %", "GST %"]
        for col, text in enumerate(headers):
            ttk.Label(item_box, text=text).grid(row=1, column=col, padx=3)

        self.i_desc = ttk.Entry(item_box, width=26)
        self.i_desc.grid(row=2, column=0, padx=3)

        self.i_hsn = ttk.Entry(item_box, width=9)
        self.i_hsn.grid(row=2, column=1, padx=3)

        self.i_qty = ttk.Entry(item_box, width=6)
        self.i_qty.insert(0, "1")
        self.i_qty.grid(row=2, column=2, padx=3)

        self.i_unit = ttk.Combobox(item_box, values=["Nos", "Pcs", "Kg", "Box", "Mtr", "Ltr", "Hrs"], width=5)
        self.i_unit.set("Nos")
        self.i_unit.grid(row=2, column=3, padx=3)

        self.i_rate = ttk.Entry(item_box, width=10)
        self.i_rate.grid(row=2, column=4, padx=3)

        self.i_disc = ttk.Entry(item_box, width=6)
        self.i_disc.insert(0, "0")
        self.i_disc.grid(row=2, column=5, padx=3)

        self.i_gst = ttk.Combobox(item_box, values=["0", "5", "12", "18", "28"], width=5, state="readonly")
        self.i_gst.set("18")
        self.i_gst.grid(row=2, column=6, padx=3)

        ttk.Button(item_box, text="+ Add", command=self.add_item).grid(row=2, column=7, padx=6)

        # Items Treeview
        cols = ("Description", "HSN", "Qty", "Rate", "Disc%", "GST%", "Total")
        self.tree = ttk.Treeview(f, columns=cols, show="headings", height=8)
        widths = [230, 75, 80, 95, 60, 60, 110]
        for col, w in zip(cols, widths):
            self.tree.heading(col, text=col)
            self.tree.column(col, width=w)
        self.tree.pack(fill="both", expand=True, pady=4)

        # Live Summary Bar
        summary_frame = ttk.LabelFrame(f, text="Live Bill Summary", padding=6)
        summary_frame.pack(fill="x", pady=4)

        self.auto_round_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            summary_frame,
            text="Auto Round-Off (Nearest ₹1)",
            variable=self.auto_round_var,
            command=self.update_live_totals,
        ).pack(side="left", padx=6)
        
        ttk.Label(summary_frame, text="Bill Discount (%):").pack(side="left", padx=(12, 4))
        self.bill_disc_entry = ttk.Entry(summary_frame, width=8)
        self.bill_disc_entry.insert(0, "0")
        self.bill_disc_entry.pack(side="left")
        self.bill_disc_entry.bind("<KeyRelease>", lambda _e: self.update_live_totals())

        self.lbl_live_totals = ttk.Label(
            summary_frame,
            text="Taxable: ₹0.00 | Tax: ₹0.00 | Round-Off: ₹0.00 | Grand Total: ₹0.00",
            font=("Segoe UI", 10, "bold"),
            foreground="#1e3a5f",
        )
        self.lbl_live_totals.pack(side="right", padx=8)

        # Bottom Action Bar
        bottom = ttk.Frame(f)
        bottom.pack(fill="x", pady=5)
        ttk.Button(bottom, text="Remove Selected Item", command=self.remove_item).pack(side="left")
        
        self.lbl_status = ttk.Label(bottom, text="", foreground="#2e7d32", font=("Segoe UI", 9, "italic"))
        self.lbl_status.pack(side="left", padx=(15, 6))

        self.progress_bar = ttk.Progressbar(bottom, mode="indeterminate", length=130)

        self.btn_print = ttk.Button(
            bottom,
            text="Open / Print Last PDF",
            command=lambda: open_file_default_app(self.last_pdf_path) if self.last_pdf_path else None,
            state="disabled",
        )
        self.btn_print.pack(side="right", padx=(6, 0))

        self.btn_generate = ttk.Button(
            bottom,
            text="Generate PDF & Log to Excel",
            command=self.start_export_thread,
        )
        self.btn_generate.pack(side="right")

    # --- TAB 3: Catalog Manager ---
    def build_catalog_tab(self):
        f = self.tab_catalog
        left = ttk.LabelFrame(f, text="Saved Customers", padding=10)
        left.pack(side="left", fill="both", expand=True, padx=(0, 8))

        self.cust_listbox = tk.Listbox(left, height=18)
        self.cust_listbox.pack(fill="both", expand=True, pady=5)
        ttk.Button(left, text="Delete Selected Customer", command=self.delete_customer).pack(pady=4)

        right = ttk.LabelFrame(f, text="Saved Items / Products", padding=10)
        right.pack(side="right", fill="both", expand=True, padx=(8, 0))

        self.prod_listbox = tk.Listbox(right, height=18)
        self.prod_listbox.pack(fill="both", expand=True, pady=5)
        ttk.Button(right, text="Delete Selected Item", command=self.delete_product).pack(pady=4)

    # --- Live Totals Calculation ---
    def update_live_totals(self):
        scheme = self.inv_scheme.get()
        is_no_tax = scheme in ("Composition Scheme", "Unregistered Retail")
        is_intra = self.p_state.get() == self.b_state.get()

        taxable = round(sum(i.taxable_value for i in self.items), 2)
        tax = 0.0 if is_no_tax else round(sum(i.tax_amount for i in self.items), 2)
        
        try:
            disc_pct = min(100.0, max(0.0, float(self.bill_disc_entry.get() or 0)))
        except ValueError:
            disc_pct = 0.0

        base_total = round(taxable + tax, 2)
        bill_disc_amt = round(base_total * (disc_pct / 100), 2)
        raw_total = max(0.0, round(base_total - bill_disc_amt, 2))
        
        grand = float(round(raw_total)) if self.auto_round_var.get() else raw_total
        round_off = round(grand - raw_total, 2)

        if is_no_tax:
            tax_str = "Tax: ₹0.00 (Exempt/Composition)"
        elif is_intra:
            cgst = round(tax / 2, 2)
            sgst = round(tax - cgst, 2)
            tax_str = f"CGST: {format_inr(cgst)} | SGST: {format_inr(sgst)}"
        else:
            tax_str = f"IGST: {format_inr(tax)}"

        self.lbl_live_totals.config(
            text=f"Taxable: {format_inr(taxable)} | {tax_str} | Round-Off: {format_inr(round_off)} | Grand Total: {format_inr(grand)}"
        )

    # --- Catalog & Dropdown Logic ---
    def refresh_dropdowns(self):
        cust_names = sorted(self.customers.keys())
        self.saved_cust_cb["values"] = cust_names
        self.cust_listbox.delete(0, "end")
        for c in cust_names:
            self.cust_listbox.insert("end", c)

        prod_names = sorted(self.products.keys())
        self.saved_prod_cb["values"] = prod_names
        self.prod_listbox.delete(0, "end")
        for p in prod_names:
            self.prod_listbox.insert("end", p)

    def fill_selected_customer(self, _event=None):
        name = self.saved_cust_cb.get()
        if name in self.customers:
            c = self.customers[name]
            self.b_name.delete(0, "end")
            self.b_name.insert(0, name)
            self.b_gstin.delete(0, "end")
            self.b_gstin.insert(0, c.get("gstin", ""))
            self.b_addr.delete(0, "end")
            self.b_addr.insert(0, c.get("address", ""))
            if c.get("state") in INDIAN_STATES:
                self.b_state.set(c["state"])
            self.update_live_totals()

    def fill_selected_product(self, _event=None):
        name = self.saved_prod_cb.get()
        if name in self.products:
            p = self.products[name]
            self.i_desc.delete(0, "end")
            self.i_desc.insert(0, name)
            self.i_hsn.delete(0, "end")
            self.i_hsn.insert(0, p.get("hsn", ""))
            self.i_unit.set(p.get("unit", "Nos"))
            self.i_rate.delete(0, "end")
            self.i_rate.insert(0, str(p.get("rate", "")))
            if self.inv_scheme.get() == "Regular GST":
                self.i_gst.set(str(p.get("gst", "18")))

    def quick_save_customer(self):
        name = self.b_name.get().strip()
        if not name:
            messagebox.showwarning("Missing Name", "Enter a Buyer Name first.")
            return
        self.customers[name] = {
            "gstin": self.b_gstin.get().strip().upper(),
            "address": self.b_addr.get().strip(),
            "state": self.b_state.get(),
        }
        self._save_json(CUSTOMERS_FILE, self.customers)
        self.refresh_dropdowns()
        messagebox.showinfo("Saved", f"Customer '{name}' saved for quick selection!")

    def quick_save_product(self):
        desc = self.i_desc.get().strip()
        if not desc:
            messagebox.showwarning("Missing Info", "Enter Item Description first.")
            return
        try:
            rate = float(self.i_rate.get() or 0)
        except ValueError:
            rate = 0.0
        self.products[desc] = {
            "hsn": self.i_hsn.get().strip(),
            "unit": self.i_unit.get().strip() or "Nos",
            "rate": rate,
            "gst": self.i_gst.get(),
        }
        self._save_json(PRODUCTS_FILE, self.products)
        self.refresh_dropdowns()
        messagebox.showinfo("Saved", f"Item '{desc}' saved to product catalog!")

    def delete_customer(self):
        sel = self.cust_listbox.curselection()
        if not sel:
            return
        name = self.cust_listbox.get(sel[0])
        del self.customers[name]
        self._save_json(CUSTOMERS_FILE, self.customers)
        self.refresh_dropdowns()

    def delete_product(self):
        sel = self.prod_listbox.curselection()
        if not sel:
            return
        name = self.prod_listbox.get(sel[0])
        del self.products[name]
        self._save_json(PRODUCTS_FILE, self.products)
        self.refresh_dropdowns()

    def on_scheme_change(self, _event=None):
        if self.inv_scheme.get() in ("Composition Scheme", "Unregistered Retail"):
            self.i_gst.set("0")
            self.i_gst.config(state="disabled")
        else:
            self.i_gst.config(state="readonly")
            self.i_gst.set("18")
        self.update_live_totals()

    # --- Profile & Invoice Actions ---
    def pick_logo(self):
        path = filedialog.askopenfilename(filetypes=[("Image Files", "*.png *.jpg *.jpeg")])
        if path:
            self.logo_path = path
            self.lbl_logo.config(text=Path(path).name)

    def save_profile(self):
        gstin_val = self.p_gstin.get().strip().upper()
        scheme_val = self.p_scheme.get()
        if not gstin_val and scheme_val != "Unregistered Retail":
            scheme_val = "Unregistered Retail"
            self.p_scheme.set(scheme_val)

        data = {
            "scheme_type": scheme_val,
            "seller_name": self.p_name.get().strip(),
            "seller_gstin": gstin_val,
            "seller_state": self.p_state.get(),
            "seller_address": self.p_addr.get().strip(),
            "seller_phone": self.p_phone.get().strip(),
            "seller_upi": self.p_upi.get().strip(),
            "bank_details": self.p_bank.get("1.0", "end").strip(),
            "logo_path": self.logo_path,
        }
        self._save_json(CONFIG_FILE, data)
        self.b_state.set(data["seller_state"])
        self.inv_scheme.set(data["scheme_type"])
        self.on_scheme_change()
        messagebox.showinfo("Saved", "Shop profile saved! It will auto-load every time you open the app.")

    def load_profile(self):
        data = self._load_json(CONFIG_FILE)
        if data:
            self.p_scheme.set(data.get("scheme_type", "Regular GST"))
            self.inv_scheme.set(data.get("scheme_type", "Regular GST"))
            self.on_scheme_change()
            self.p_name.insert(0, data.get("seller_name", ""))
            self.p_gstin.insert(0, data.get("seller_gstin", ""))
            self.p_state.set(data.get("seller_state", "29-Karnataka"))
            self.b_state.set(data.get("seller_state", "29-Karnataka"))
            self.p_addr.insert(0, data.get("seller_address", ""))
            self.p_phone.insert(0, data.get("seller_phone", ""))
            self.p_upi.insert(0, data.get("seller_upi", ""))
            self.p_bank.insert("1.0", data.get("bank_details", ""))
            self.logo_path = data.get("logo_path")
            if self.logo_path:
                self.lbl_logo.config(text=Path(self.logo_path).name)

    def refresh_next_invoice_number(self):
        next_num = 1
        if EXCEL_FILE.exists():
            wb = openpyxl.load_workbook(EXCEL_FILE)
            ws = wb.active
            next_num = ws.max_row
        fy = get_indian_fy()
        self.inv_no.delete(0, "end")
        self.inv_no.insert(0, f"INV/{fy}/{next_num:04d}")

    def add_item(self):
        try:
            is_no_tax = self.inv_scheme.get() in ("Composition Scheme", "Unregistered Retail")
            gst_val = 0.0 if is_no_tax else float(self.i_gst.get())
            item = LineItem(
                description=self.i_desc.get().strip(),
                hsn_sac=self.i_hsn.get().strip(),
                quantity=float(self.i_qty.get()),
                unit=self.i_unit.get().strip(),
                rate=float(self.i_rate.get()),
                discount_pct=float(self.i_disc.get() or 0),
                gst_rate=gst_val,
            )
            self.items.append(item)
            self.tree.insert("", "end", values=(
                item.description,
                item.hsn_sac or "-",
                f"{item.quantity} {item.unit}",
                format_inr(item.rate),
                f"{item.discount_pct:.0f}%",
                f"{item.gst_rate:.0f}%",
                format_inr(item.total),
            ))
            self.i_desc.delete(0, "end")
            self.i_rate.delete(0, "end")
            self.i_disc.delete(0, "end")
            self.i_disc.insert(0, "0")
            self.update_live_totals()
        except (ValueError, ValidationError) as e:
            messagebox.showerror("Invalid Item", f"Please check item fields:\n{e}")

    def remove_item(self):
        selected = self.tree.selection()
        if not selected:
            return
        idx = self.tree.index(selected[0])
        self.tree.delete(selected[0])
        self.items.pop(idx)
        self.update_live_totals()

    def start_export_thread(self):
        try:
            inv = GSTInvoice(
                scheme_type=self.inv_scheme.get(),
                seller_name=self.p_name.get().strip(),
                seller_gstin=self.p_gstin.get().strip(),
                seller_address=self.p_addr.get().strip(),
                seller_state=self.p_state.get(),
                seller_phone=self.p_phone.get().strip(),
                seller_upi=self.p_upi.get().strip(),
                bank_details=self.p_bank.get("1.0", "end").strip(),
                logo_path=self.logo_path,
                invoice_number=self.inv_no.get().strip(),
                invoice_date=self.inv_date.get().strip(),
                buyer_name=self.b_name.get().strip(),
                buyer_gstin=self.b_gstin.get().strip(),
                buyer_address=self.b_addr.get().strip(),
                place_of_supply=self.b_state.get(),
                auto_round_off=self.auto_round_var.get(),
                overall_discount_pct=float(self.bill_disc_entry.get() or 0),
                items=list(self.items),
            )
        except (ValueError, ValidationError) as e:
            messagebox.showerror("Validation Error", f"Check Shop Profile & Invoice fields:\n{e}")
            return

        self.btn_generate.config(state="disabled")
        self.lbl_status.config(text="Generating PDF & logging to Excel...", foreground="#1e3a5f")
        self.progress_bar.pack(side="left", padx=4)
        self.progress_bar.start(12)

        def worker():
            try:
                OUTPUT_DIR.mkdir(exist_ok=True)
                safe_inv = inv.invoice_number.replace("/", "-").replace("\\", "-")
                pdf_path = OUTPUT_DIR / f"{safe_inv}.pdf"

                generate_gst_pdf(inv, pdf_path)
                log_to_gst_register(inv, EXCEL_FILE)

                self.root.after(0, lambda: self.on_export_success(pdf_path))
            except Exception as exc:
                self.root.after(0, lambda e=exc: self.on_export_error(e))

        threading.Thread(target=worker, daemon=True).start()

    def on_export_success(self, pdf_path: Path):
        self.progress_bar.stop()
        self.progress_bar.pack_forget()
        self.last_pdf_path = pdf_path
        self.btn_generate.config(state="normal")
        self.btn_print.config(state="normal")
        self.lbl_status.config(text=f"Saved: {pdf_path.name}", foreground="#2e7d32")

        self.items.clear()
        for row in self.tree.get_children():
            self.tree.delete(row)
        self.b_name.delete(0, "end")
        self.b_gstin.delete(0, "end")
        self.b_addr.delete(0, "end")
        self.bill_disc_entry.delete(0, "end")
        self.bill_disc_entry.insert(0, "0")
        self.refresh_next_invoice_number()
        self.update_live_totals()

        if messagebox.askyesno(
            "Invoice Created",
            f"PDF saved: {pdf_path}\nLogged to Excel: {EXCEL_FILE}\n\nOpen PDF now to view or print?"
        ):
            open_file_default_app(pdf_path)

    def on_export_error(self, exc: Exception):
        self.progress_bar.stop()
        self.progress_bar.pack_forget()
        self.btn_generate.config(state="normal")
        self.lbl_status.config(text="Export failed.", foreground="#c62828")
        messagebox.showerror("Error", f"Failed to generate invoice:\n{exc}")


if __name__ == "__main__":
    root = tk.Tk()
    app = VendorInvoiceApp(root)
    root.mainloop()