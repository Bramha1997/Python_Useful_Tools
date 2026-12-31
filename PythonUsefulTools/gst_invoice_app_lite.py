import os
import re
import io
import sys
import json
import tempfile
import threading
import subprocess
import urllib.parse
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from datetime import date
from pathlib import Path
from typing import List, Optional, Dict
from datetime import datetime
import openpyxl

from pydantic import BaseModel, Field, field_validator, model_validator, ValidationError

from PIL import Image, ImageDraw
from fpdf import FPDF, XPos, YPos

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

STATE_CODE_MAP = {s[:2]: s for s in INDIAN_STATES}

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")
GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

CONFIG_FILE = Path("vendor_profile.json")
CUSTOMERS_FILE = Path("saved_customers.json")
PRODUCTS_FILE = Path("saved_products.json")
OUTPUT_DIR = Path("GST_Invoices")
EXCEL_FILE = OUTPUT_DIR / "GST_Sales_Register.xlsx"
SNAPSHOT_DIR = OUTPUT_DIR / "snapshots"


def validate_gstin_checksum(gstin: str) -> bool:
    """Validates 15-character Indian GSTIN format and Luhn mod-36 checksum digit."""
    if not GSTIN_REGEX.match(gstin):
        return False
    factor = 1
    total = 0
    for ch in gstin[:14]:
        code_point = GSTIN_CHARS.index(ch)
        digit = factor * code_point
        factor = 2 if factor == 1 else 1
        digit = (digit // 36) + (digit % 36)
        total += digit
    check_code = (36 - (total % 36)) % 36
    return GSTIN_CHARS[check_code] == gstin[14]


def get_date_stamp(date_str: Optional[str] = None) -> str:
    """Returns YYYYMMDD string for sortable, Excel-filterable daily invoice numbering."""
    if date_str:
        try:
            dt = datetime.strptime(date_str.strip(), "%Y-%m-%d").date()
            return dt.strftime("%Y%m%d")
        except ValueError:
            pass
    return date.today().strftime("%Y%m%d")


def format_inr(amount: float, symbol: str = "Rs. ") -> str:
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
    return f"{sign}{symbol}{whole}.{dec}"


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
    """Pure-Python QR Code generator (Versions 1-10, Byte Mode, ECC-L) using Pillow."""
    # (version, matrix_size, byte_capacity, ecc_cw_per_block, num_blocks, align_coords)
    VERSIONS = [
        (1, 21, 17, 7, 1, []),
        (2, 25, 32, 10, 1, [6, 18]),
        (3, 29, 53, 15, 1, [6, 22]),
        (4, 33, 78, 20, 1, [6, 26]),
        (5, 37, 106, 26, 1, [6, 30]),
        (6, 41, 134, 18, 2, [6, 34]),
        (7, 45, 154, 20, 2, [6, 22, 38]),
        (8, 49, 192, 24, 2, [6, 24, 42]),
        (9, 53, 230, 30, 2, [6, 26, 46]),
        (10, 57, 271, 18, 4, [6, 28, 50]),
    ]

    VERSION_INFO_BITS = {
        7: 0x07C94,
        8: 0x085BC,
        9: 0x09A99,
        10: 0x0A4D3,
    }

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
        for ver, size, cap, ecc, blocks, align in cls.VERSIONS:
            if len(raw) <= cap:
                chosen = (ver, size, cap, ecc, blocks, align)
                break
        if chosen is None:
            raise ValueError(f"UPI string ({len(raw)} bytes) exceeds max QR capacity (271 bytes).")

        ver, size, cap, ecc_per_block, num_blocks, align_coords = chosen
        char_count_bits = 8 if ver <= 9 else 16

        bits = [0, 1, 0, 0]
        for i in range(char_count_bits - 1, -1, -1):
            bits.append((len(raw) >> i) & 1)
        for b in raw:
            for i in range(7, -1, -1):
                bits.append((b >> i) & 1)

        total_data_cw = cap + (2 if ver <= 9 else 3)
        bits.extend([0] * min(4, total_data_cw * 8 - len(bits)))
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
        while len(codewords) < total_data_cw:
            codewords.append(pad_bytes[idx % 2])
            idx += 1

        # Split data into blocks & interleave (supports multi-block versions 6-10)
        base_len = total_data_cw // num_blocks
        extra = total_data_cw % num_blocks
        data_blocks = []
        ecc_blocks = []
        offset = 0
        for b_idx in range(num_blocks):
            b_len = base_len + (1 if b_idx >= num_blocks - extra else 0)
            block = codewords[offset:offset + b_len]
            offset += b_len
            data_blocks.append(block)
            ecc_blocks.append(cls._rs_encode(block, ecc_per_block))

        all_cw = []
        max_data_len = max(len(b) for b in data_blocks)
        for i in range(max_data_len):
            for b in data_blocks:
                if i < len(b):
                    all_cw.append(b[i])
        for i in range(ecc_per_block):
            for eb in ecc_blocks:
                all_cw.append(eb[i])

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

        # Version info bits for Version 7+
        if ver in cls.VERSION_INFO_BITS:
            v_bits = cls.VERSION_INFO_BITS[ver]
            for i in range(18):
                bit = (v_bits >> i) & 1
                r = i // 3
                c = size - 11 + (i % 3)
                set_func(r, c, bit)
                set_func(c, r, bit)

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
    hsn_sac: str = ""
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
    scheme_type: str = "Regular GST"
    seller_name: str = Field(..., min_length=1)
    seller_gstin: str = ""
    seller_address: str = Field(..., min_length=1)
    seller_state: str
    seller_phone: str = ""
    seller_upi: str = ""
    bank_details: str = ""
    logo_path: Optional[str] = None
    footer_note: str = "Thank you for your business! Visit again!"

    invoice_number: str = Field(..., min_length=1)
    invoice_date: str
    reverse_charge: str = "No"
    auto_round_off: bool = True
    overall_discount_pct: float = Field(0.0, ge=0, le=100)
    payment_status: str = "Paid"  # "Paid", "Unpaid", "Partially Paid"
    partial_paid_amount: float = Field(0.0, ge=0)

    buyer_name: str = Field(..., min_length=1)
    buyer_phone: str = Field(..., min_length=10)
        
    buyer_gstin: str = ""
    buyer_address: str = ""
    place_of_supply: str
    
    @field_validator("buyer_name")
    @classmethod
    def check_buyer_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Buyer Name is mandatory.")
        return v

    @field_validator("buyer_phone")
    @classmethod
    def check_buyer_phone(cls, v: str) -> str:
        # Strip spaces, hyphens, and optional +91 / 91 country prefix
        digits = re.sub(r"[\s\-()]+", "", v.strip())
        if digits.startswith("+91"):
            digits = digits[3:]
        elif digits.startswith("91") and len(digits) == 12:
            digits = digits[2:]
        if not re.match(r"^[6-9][0-9]{9}$", digits):
            raise ValueError("Buyer Mobile must be a valid 10-digit Indian mobile number (starting with 6-9).")
        return digits

    items: List[LineItem] = Field(..., min_length=1)

    @field_validator("seller_gstin", "buyer_gstin")
    @classmethod
    def check_gstin(cls, v: str) -> str:
        v = v.strip().upper()
        if not v:
            return ""
        if len(v) != 15:
            raise ValueError("GSTIN must be exactly 15 characters (or leave blank if unregistered).")
        if not validate_gstin_checksum(v):
            raise ValueError(f"Invalid GSTIN format or checksum digit: {v}")
        return v
        
    @model_validator(mode="after")
    def check_payment_amounts(self):
        if self.payment_status == "Partially Paid":
            if self.partial_paid_amount <= 0:
                raise ValueError("For 'Partially Paid', enter an Amount Paid greater than 0.")
            if self.partial_paid_amount >= self.grand_total:
                raise ValueError(
                    f"Partial amount ({format_inr(self.partial_paid_amount)}) must be less than Grand Total ({format_inr(self.grand_total)}). Select 'Paid' instead."
                )
        return self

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
    def subtotal_before_overall_discount(self) -> float:
        return round(sum(i.taxable_value for i in self.items), 2)

    @property
    def overall_discount_amount(self) -> float:
        """GST-Compliant: Overall discount is deducted from taxable value BEFORE tax."""
        return round(self.subtotal_before_overall_discount * (self.overall_discount_pct / 100), 2)

    @property
    def total_taxable(self) -> float:
        """Net taxable value after pre-tax overall discount."""
        return max(0.0, round(self.subtotal_before_overall_discount - self.overall_discount_amount, 2))

    def _effective_item_taxable(self, item: LineItem) -> float:
        factor = 1.0 - (self.overall_discount_pct / 100.0)
        return round(item.taxable_value * factor, 2)

    @property
    def total_tax(self) -> float:
        """GST computed on post-discount taxable value of each line item."""
        if not self.is_tax_invoice:
            return 0.0
        return round(sum(round(self._effective_item_taxable(i) * (i.gst_rate / 100), 2) for i in self.items), 2)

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
    def pre_round_total(self) -> float:
        return max(0.0, round(self.total_taxable + self.total_tax, 2))

    @property
    def round_off_amount(self) -> float:
        if not self.auto_round_off:
            return 0.0
        return round(round(self.pre_round_total) - self.pre_round_total, 2)

    @property
    def grand_total(self) -> float:
        return round(self.pre_round_total + self.round_off_amount, 2)
        
    @property
    def effective_amount_paid(self) -> float:
        if self.payment_status == "Paid":
            return self.grand_total
        elif self.payment_status == "Partially Paid":
            return round(self.partial_paid_amount, 2)
        return 0.0

    @property
    def balance_due(self) -> float:
        return max(0.0, round(self.grand_total - self.effective_amount_paid, 2))

    def get_hsn_summary(self) -> List[dict]:
        """Groups post-discount taxable value and GST amounts by (HSN/SAC, GST Rate)."""
        groups: Dict[tuple, dict] = {}
        for item in self.items:
            hsn = item.hsn_sac.strip() or "N/A"
            rate = item.gst_rate if self.is_tax_invoice else 0.0
            key = (hsn, rate)
            eff_taxable = self._effective_item_taxable(item)
            tax_amt = round(eff_taxable * (rate / 100), 2) if self.is_tax_invoice else 0.0
            if key not in groups:
                groups[key] = {
                    "hsn": hsn,
                    "rate": rate,
                    "taxable": 0.0,
                    "cgst": 0.0,
                    "sgst": 0.0,
                    "igst": 0.0,
                    "total_tax": 0.0,
                }
            groups[key]["taxable"] = round(groups[key]["taxable"] + eff_taxable, 2)
            groups[key]["total_tax"] = round(groups[key]["total_tax"] + tax_amt, 2)
            if self.is_tax_invoice:
                if self.is_intra_state:
                    c = round(tax_amt / 2, 2)
                    s = round(tax_amt - c, 2)
                    groups[key]["cgst"] = round(groups[key]["cgst"] + c, 2)
                    groups[key]["sgst"] = round(groups[key]["sgst"] + s, 2)
                else:
                    groups[key]["igst"] = round(groups[key]["igst"] + tax_amt, 2)
        return list(groups.values())

def build_upi_uri(inv: GSTInvoice) -> str:
    payable = inv.balance_due
    if not inv.seller_upi.strip() or payable <= 0:
        return ""
    params = {
        "pa": inv.seller_upi.strip(),
        "pn": inv.seller_name.strip()[:50],
        "am": f"{payable:.2f}",
        "cu": "INR",
        "tn": f"Inv {inv.invoice_number}"[:40],
    }
    return "upi://pay?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def generate_pdf_fpdf2(inv: GSTInvoice, pdf_path: Path) -> Optional[str]:
    """Generates a clean A4 GST invoice PDF instantly using fpdf2. Returns warning string if any."""
    qr_warning = None
    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=12)
    pdf.add_page()

    navy = (26, 54, 93)
    slate = (74, 85, 104)
    light_bg = (247, 250, 252)
    border_gray = (203, 213, 224)
    dark_text = (26, 32, 44)

    # Header Title & Banner
    if inv.is_unregistered_seller:
        doc_title = "RETAIL INVOICE / CASH MEMO"
        subtitle = "Supply by Unregistered Dealer (Not Liable to Collect GST)"
    elif inv.is_composition:
        doc_title = "BILL OF SUPPLY"
        subtitle = "Composition Taxable Person, Not Eligible to Collect Tax on Supplies"
    else:
        doc_title = "TAX INVOICE"
        subtitle = "Issued under Section 31 of the CGST Act, 2017"

    pdf.set_draw_color(*border_gray)
    pdf.set_line_width(0.3)

    # Top Header Box
    start_y = pdf.get_y()
    left_x = 10
    logo_offset = 0

    if inv.logo_path and Path(inv.logo_path).exists():
        try:
            pdf.image(inv.logo_path, x=11, y=start_y + 1, w=18, h=18)
            logo_offset = 21
        except Exception:
            logo_offset = 0

    pdf.set_xy(left_x + logo_offset, start_y)
    pdf.set_font("Helvetica", "B", 13)
    pdf.set_text_color(*navy)
    pdf.cell(115 - logo_offset, 6, inv.seller_name, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_x(left_x + logo_offset)
    pdf.set_font("Helvetica", "", 8.5)
    pdf.set_text_color(*dark_text)
    pdf.multi_cell(115 - logo_offset, 4.2, inv.seller_address)

    pdf.set_x(left_x + logo_offset)
    seller_meta = f"State: {inv.seller_state}"
    if inv.seller_phone.strip():
        seller_meta += f"  |  Ph: {inv.seller_phone.strip()}"
    pdf.cell(115 - logo_offset, 4.5, seller_meta, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    if inv.seller_gstin.strip():
        pdf.set_x(left_x + logo_offset)
        pdf.set_font("Helvetica", "B", 8.5)
        pdf.cell(115 - logo_offset, 4.5, f"GSTIN: {inv.seller_gstin.strip()}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    left_end_y = pdf.get_y()

    # Right Header Info (Invoice Title & Meta)
    pdf.set_xy(128, start_y)
    pdf.set_font("Helvetica", "B", 13)
    pdf.set_text_color(*navy)
    pdf.cell(72, 6, doc_title, align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_x(128)
    pdf.set_font("Helvetica", "I", 7.5)
    pdf.set_text_color(*slate)
    pdf.multi_cell(72, 3.8, subtitle, align="R")

    pdf.set_x(128)
    pdf.set_font("Helvetica", "B", 8.5)
    pdf.set_text_color(*dark_text)
    pdf.cell(72, 4.5, f"Invoice No: {inv.invoice_number}", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_x(128)
    pdf.set_font("Helvetica", "", 8.5)
    pdf.cell(72, 4.5, f"Date: {inv.invoice_date}", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    if inv.is_tax_invoice:
        pdf.set_x(128)
        pdf.cell(72, 4.5, f"Reverse Charge: {inv.reverse_charge}", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    status_colors = {
        "Paid": (22, 101, 52),
        "Partially Paid": (180, 83, 9),
        "Unpaid": (185, 28, 28),
    }
    pdf.set_x(128)
    pdf.set_font("Helvetica", "B", 8.5)
    pdf.set_text_color(*status_colors.get(inv.payment_status, dark_text))
    pdf.cell(72, 4.5, f"Payment Status: {inv.payment_status.upper()}", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(*dark_text)

    right_end_y = pdf.get_y()
    header_bottom = max(left_end_y, right_end_y) + 2
    pdf.line(10, header_bottom, 200, header_bottom)
    pdf.set_y(header_bottom + 3)

    # Buyer / Billed To Block
    pdf.set_fill_color(*light_bg)
    box_y = pdf.get_y()
    pdf.set_font("Helvetica", "B", 8.5)
    pdf.set_text_color(*navy)
    pdf.cell(190, 5, "  BILLED TO / RECIPIENT DETAILS", border=1, fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_font("Helvetica", "B", 9)
    pdf.set_text_color(*dark_text)
    buyer_header = f"  {inv.buyer_name}"
    if inv.buyer_phone.strip():
        buyer_header += f"   (Ph: {inv.buyer_phone.strip()})"
    pdf.cell(120, 5, buyer_header, border="L")
    
    pdf.set_font("Helvetica", "", 8.5)
    pdf.cell(70, 5, f"Place of Supply: {inv.place_of_supply}  ", border="R", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    buyer_line2 = f"  Address: {inv.buyer_address.strip() or 'N/A'}"
    buyer_gst_txt = f"GSTIN: {inv.buyer_gstin.strip()}  " if inv.buyer_gstin.strip() else "GSTIN: Unregistered  "
    pdf.cell(120, 5, buyer_line2[:68], border="LB")
    pdf.cell(70, 5, buyer_gst_txt, border="RB", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(3)

    # Line Items Table
    if inv.is_tax_invoice:
        headers = ["#", "Description", "HSN/SAC", "Qty", "Unit", "Rate", "Disc%", "Taxable", "GST%", "Total"]
        widths = [8, 56, 18, 13, 12, 20, 12, 21, 11, 19]
        aligns = ["C", "L", "C", "R", "C", "R", "R", "R", "R", "R"]
    else:
        headers = ["#", "Description", "HSN/SAC", "Qty", "Unit", "Rate", "Disc%", "Amount"]
        widths = [10, 74, 22, 15, 14, 22, 13, 20]
        aligns = ["C", "L", "C", "R", "C", "R", "R", "R"]

    pdf.set_fill_color(*navy)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 8)
    for h, w, a in zip(headers, widths, aligns):
        pdf.cell(w, 6.5, h, border=1, align=a, fill=True)
    pdf.ln()

    pdf.set_font("Helvetica", "", 8)
    pdf.set_text_color(*dark_text)
    for idx, item in enumerate(inv.items, start=1):
        fill = (idx % 2 == 0)
        pdf.set_fill_color(250, 252, 255) if fill else pdf.set_fill_color(255, 255, 255)
        desc = item.description if len(item.description) <= 34 else item.description[:31] + "..."
        if inv.is_tax_invoice:
            row_vals = [
                str(idx),
                desc,
                item.hsn_sac or "-",
                f"{item.quantity:g}",
                item.unit,
                f"{item.rate:,.2f}",
                f"{item.discount_pct:g}%",
                f"{item.taxable_value:,.2f}",
                f"{item.gst_rate:g}%",
                f"{item.total:,.2f}",
            ]
        else:
            row_vals = [
                str(idx),
                desc,
                item.hsn_sac or "-",
                f"{item.quantity:g}",
                item.unit,
                f"{item.rate:,.2f}",
                f"{item.discount_pct:g}%",
                f"{item.taxable_value:,.2f}",
            ]
        for val, w, a in zip(row_vals, widths, aligns):
            pdf.cell(w, 6, val, border=1, align=a, fill=fill)
        pdf.ln()

    pdf.ln(3)

    # Totals & Payment Section (Left: Words + Bank + UPI QR, Right: Totals Table)
    section_y = pdf.get_y()
    left_w = 112
    right_x = 125
    right_w = 75

    # Right Side Totals Breakdown
    totals_rows = [("Items Taxable Subtotal:", format_inr(inv.subtotal_before_overall_discount))]
    if inv.overall_discount_pct > 0:
        totals_rows.append((f"Overall Discount ({inv.overall_discount_pct:g}% Pre-Tax):", f"-{format_inr(inv.overall_discount_amount)}"))
        totals_rows.append(("Net Taxable Value:", format_inr(inv.total_taxable)))

    if inv.is_tax_invoice:
        if inv.is_intra_state:
            totals_rows.append(("CGST:", format_inr(inv.cgst)))
            totals_rows.append(("SGST:", format_inr(inv.sgst)))
        else:
            totals_rows.append(("IGST:", format_inr(inv.igst)))

    if inv.auto_round_off and inv.round_off_amount != 0:
        sign = "+" if inv.round_off_amount > 0 else ""
        totals_rows.append(("Round Off:", f"{sign}{inv.round_off_amount:.2f}"))

    pdf.set_font("Helvetica", "", 8.5)
    for label, val in totals_rows:
        pdf.set_x(right_x)
        pdf.cell(45, 5.5, label, border=1)
        pdf.cell(30, 5.5, val, border=1, align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_x(right_x)
    pdf.set_fill_color(*navy)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 9.5)
    pdf.cell(45, 7, "GRAND TOTAL:", border=1, fill=True)
    pdf.cell(30, 7, format_inr(inv.grand_total), border=1, align="R", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(*dark_text)
    pdf.set_font("Helvetica", "", 8.5)
    pdf.set_x(right_x)
    pdf.cell(45, 5.5, f"Amount Paid ({inv.payment_status}):", border=1)
    pdf.cell(30, 5.5, format_inr(inv.effective_amount_paid), border=1, align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_x(right_x)
    pdf.set_font("Helvetica", "B", 8.5)
    pdf.set_text_color(185, 28, 28) if inv.balance_due > 0 else pdf.set_text_color(22, 101, 52)
    pdf.cell(45, 6, "Balance Due:", border=1)
    pdf.cell(30, 6, format_inr(inv.balance_due), border=1, align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(*dark_text)
    totals_end_y = pdf.get_y()

    # Left Side: Amount in Words, Bank Details & UPI QR
    pdf.set_xy(10, section_y)
    pdf.set_text_color(*dark_text)
    pdf.set_font("Helvetica", "B", 8)
    pdf.cell(left_w, 4.5, "Amount Chargeable (in words):", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "I", 8.5)
    pdf.multi_cell(left_w, 4.5, number_to_inr_words(inv.grand_total))
    pdf.ln(1.5)

    qr_bottom_y = pdf.get_y()
    upi_uri = build_upi_uri(inv)
    qr_tmp_path = None
    qr_placed = False
    if upi_uri:
        try:
            qr_img = PureQR.make_qr_image(upi_uri, box_size=4, border=2)
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                qr_tmp_path = tf.name
                qr_img.save(qr_tmp_path, format="PNG")
            pdf.image(qr_tmp_path, x=10, y=pdf.get_y(), w=26, h=26)
            qr_placed = True
            qr_bottom_y = pdf.get_y() + 27
        except ValueError as e:
            qr_warning = str(e)

    text_x = 38 if qr_placed else 10
    text_w = left_w - (28 if qr_placed else 0)
    if qr_placed:
        pdf.set_xy(text_x, pdf.get_y())
        pdf.set_font("Helvetica", "B", 8)
        pdf.set_text_color(*navy)
        pdf.cell(text_w, 4.5, f"Scan to Pay Due ({format_inr(inv.balance_due)})" if inv.payment_status == "Partially Paid" else "Scan to Pay via UPI", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_x(text_x)
        pdf.set_font("Helvetica", "", 7.5)
        pdf.set_text_color(*dark_text)
        pdf.cell(text_w, 4, f"UPI ID: {inv.seller_upi.strip()}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    if inv.bank_details.strip():
        pdf.set_x(text_x)
        pdf.set_font("Helvetica", "B", 8)
        pdf.cell(text_w, 4.5, "Bank Details:", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_x(text_x)
        pdf.set_font("Helvetica", "", 7.5)
        pdf.multi_cell(text_w, 3.8, inv.bank_details.strip())

    left_block_end = max(pdf.get_y(), qr_bottom_y, totals_end_y) + 4
    pdf.set_y(left_block_end)

    # HSN / SAC Tax Summary Table (for Regular GST Invoices)
    if inv.is_tax_invoice:
        hsn_rows = inv.get_hsn_summary()
        if hsn_rows:
            pdf.set_font("Helvetica", "B", 8.5)
            pdf.set_text_color(*navy)
            pdf.cell(190, 5.5, "HSN / SAC Tax Summary", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

            if inv.is_intra_state:
                h_cols = ["HSN/SAC", "Taxable Value", "GST Rate", "CGST Amt", "SGST Amt", "Total Tax"]
                h_widths = [32, 36, 24, 32, 32, 34]
            else:
                h_cols = ["HSN/SAC", "Taxable Value", "GST Rate", "IGST Amt", "Total Tax"]
                h_widths = [40, 44, 30, 38, 38]

            pdf.set_fill_color(*light_bg)
            pdf.set_text_color(*dark_text)
            pdf.set_font("Helvetica", "B", 7.5)
            for col, w in zip(h_cols, h_widths):
                pdf.cell(w, 5.5, col, border=1, align="C" if col in ("HSN/SAC", "GST Rate") else "R", fill=True)
            pdf.ln()

            pdf.set_font("Helvetica", "", 7.5)
            for hr in hsn_rows:
                if inv.is_intra_state:
                    vals = [
                        hr["hsn"],
                        f"{hr['taxable']:,.2f}",
                        f"{hr['rate']:g}%",
                        f"{hr['cgst']:,.2f}",
                        f"{hr['sgst']:,.2f}",
                        f"{hr['total_tax']:,.2f}",
                    ]
                else:
                    vals = [
                        hr["hsn"],
                        f"{hr['taxable']:,.2f}",
                        f"{hr['rate']:g}%",
                        f"{hr['igst']:,.2f}",
                        f"{hr['total_tax']:,.2f}",
                    ]
                for val, col, w in zip(vals, h_cols, h_widths):
                    pdf.cell(w, 5, val, border=1, align="C" if col in ("HSN/SAC", "GST Rate") else "R")
                pdf.ln()
            pdf.ln(3)

    # E-Way Bill Notice if Grand Total > Rs. 50,000
    if inv.grand_total > 50000:
        pdf.set_font("Helvetica", "I", 7.5)
        pdf.set_text_color(180, 83, 9)
        pdf.cell(190, 4.5, "Note: Invoice value exceeds Rs. 50,000. Generate E-Way Bill if transporting goods.", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    # Signature Footer
    pdf.ln(4)
    pdf.set_text_color(*dark_text)
    pdf.set_font("Helvetica", "", 8)
    pdf.cell(110, 5, "Declaration: Certified that the particulars given above are true and correct.", border=0)
    pdf.set_font("Helvetica", "B", 8.5)
    pdf.cell(80, 5, f"For {inv.seller_name}", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(7)
    pdf.set_font("Helvetica", "", 8)
    pdf.cell(190, 4.5, "Authorised Signatory", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    if inv.footer_note.strip():
        pdf.ln(5)
        pdf.set_font("Helvetica", "B", 9.5)
        pdf.set_text_color(*navy)
        pdf.cell(190, 6, inv.footer_note.strip(), align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.output(str(pdf_path))
    if qr_tmp_path and os.path.exists(qr_tmp_path):
        try:
            os.remove(qr_tmp_path)
        except OSError:
            pass
    return qr_warning


def append_to_excel_register(inv: GSTInvoice, pdf_path: Path, excel_path: Path):
    excel_path.parent.mkdir(parents=True, exist_ok=True)
    headers = [
        "Invoice Date", "Invoice Number", "Scheme Type", "Buyer Name", "Buyer Mobile", "Buyer GSTIN",
        "Place of Supply", "Supply Type", "Items Subtotal", "Overall Disc %",
        "Net Taxable Value", "CGST", "SGST", "IGST", "Total GST", "Round Off",
        "Grand Total", "Payment Status", "Amount Paid", "Balance Due", "PDF File"
    ]
    if excel_path.exists():
        wb = openpyxl.load_workbook(excel_path)
        ws = wb.active
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Sales Register"
        ws.append(headers)

    supply_type = "Exempt/Unreg" if not inv.is_tax_invoice else ("Intra-State" if inv.is_intra_state else "Inter-State")
    row = [
        inv.invoice_date,
        inv.invoice_number,
        inv.scheme_type,
        inv.buyer_name,
        inv.buyer_phone.strip() or "-",
        inv.buyer_gstin or "Unregistered",
        inv.place_of_supply,
        supply_type,
        inv.subtotal_before_overall_discount,
        inv.overall_discount_pct,
        inv.total_taxable,
        inv.cgst,
        inv.sgst,
        inv.igst,
        inv.total_tax,
        inv.round_off_amount,
        inv.grand_total,
        inv.payment_status,
        inv.effective_amount_paid,
        inv.balance_due,
        pdf_path.name,
    ]
    ws.append(row)
    wb.save(excel_path)

def get_pending_invoices_from_excel(excel_path: Path) -> List[dict]:
    """Reads all Unpaid or Partially Paid rows from GST_Sales_Register.xlsx."""
    if not excel_path.exists():
        return []
    wb = openpyxl.load_workbook(excel_path, data_only=True)
    ws = wb.active
    headers = [cell.value for cell in ws[1]]
    required = ["Invoice Date", "Invoice Number", "Buyer Name", "Grand Total", "Payment Status", "Amount Paid", "Balance Due"]
    if not all(col in headers for col in required):
        return []

    idx = {col: headers.index(col) + 1 for col in required}
    pending = []
    for r in range(2, ws.max_row + 1):
        status = str(ws.cell(r, idx["Payment Status"]).value or "").strip()
        bal = float(ws.cell(r, idx["Balance Due"]).value or 0)
        if status in ("Unpaid", "Partially Paid") and bal > 0:
            pending.append({
                "row": r,
                "date": str(ws.cell(r, idx["Invoice Date"]).value or ""),
                "inv_no": str(ws.cell(r, idx["Invoice Number"]).value or ""),
                "buyer": str(ws.cell(r, idx["Buyer Name"]).value or ""),
                "grand_total": float(ws.cell(r, idx["Grand Total"]).value or 0),
                "status": status,
                "paid": float(ws.cell(r, idx["Amount Paid"]).value or 0),
                "balance": bal,
            })
    return pending

def update_invoice_payment_in_excel(excel_path: Path, row_idx: int, additional_paid: float) -> dict:
    """Adds additional_paid to the specified row and updates Payment Status & Balance Due."""
    wb = openpyxl.load_workbook(excel_path)
    ws = wb.active
    headers = [cell.value for cell in ws[1]]

    c_total = headers.index("Grand Total") + 1
    c_status = headers.index("Payment Status") + 1
    c_paid = headers.index("Amount Paid") + 1
    c_bal = headers.index("Balance Due") + 1
    c_pdf = headers.index("PDF File") + 1

    grand_total = float(ws.cell(row_idx, c_total).value or 0)
    prev_paid = float(ws.cell(row_idx, c_paid).value or 0)
    pdf_file = str(ws.cell(row_idx, c_pdf).value or "")
    new_paid = round(prev_paid + additional_paid, 2)
    new_bal = max(0.0, round(grand_total - new_paid, 2))
    new_status = "Paid" if new_bal == 0 else "Partially Paid"

    ws.cell(row_idx, c_paid, new_paid)
    ws.cell(row_idx, c_bal, new_bal)
    ws.cell(row_idx, c_status, new_status)
    wb.save(excel_path)
    return {"status": new_status, "paid": new_paid, "balance": new_bal, "pdf_file": pdf_file}

class GSTInvoiceApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("GST Invoice & Retail Billing Generator (Pro)")
        self.root.geometry("1120x820")
        self.root.minsize(980, 720)
        self._maximize_window()

        self.items: List[LineItem] = []
        self.editing_index: Optional[int] = None
        self.logo_path: Optional[str] = None
        self.saved_customers: dict = self._load_json(CUSTOMERS_FILE, {})
        self.saved_products: dict = self._load_json(PRODUCTS_FILE, {})
        self.profile: dict = self._load_json(CONFIG_FILE, {})

        self._build_ui()
        self._load_profile_into_ui()
        self.refresh_next_invoice_number()
        self._on_payment_status_change()
        self._recalculate_totals()

    def _maximize_window(self):
        if sys.platform == "win32":
            self.root.state("zoomed")
        elif sys.platform == "darwin":
            self.root.attributes("-zoomed", True)
        else:
            try:
                self.root.attributes("-zoomed", True)
            except tk.TclError:
                w = self.root.winfo_screenwidth()
                h = self.root.winfo_screenheight()
                self.root.geometry(f"{w}x{h}+0+0")

    @staticmethod
    def _load_json(path: Path, default):
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return default
        return default

    @staticmethod
    def _save_json(path: Path, data):
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=10)
        main.pack(fill="both", expand=True)

        # Top Section: Seller & Invoice Meta
        top_pane = ttk.Frame(main)
        top_pane.pack(fill="x", pady=(0, 6))

        seller_lf = ttk.LabelFrame(top_pane, text="Seller / Business Profile", padding=8)
        seller_lf.pack(side="left", fill="both", expand=True, padx=(0, 6))

        ttk.Label(seller_lf, text="Billing Mode:").grid(row=0, column=0, sticky="w")
        self.scheme_var = tk.StringVar(value="Regular GST")
        self.scheme_cb = ttk.Combobox(
            seller_lf, textvariable=self.scheme_var, state="readonly", width=22,
            values=["Regular GST", "Composition Scheme", "Unregistered Retail"]
        )
        self.scheme_cb.grid(row=0, column=1, sticky="w", padx=4, pady=2)
        self.scheme_cb.bind("<<ComboboxSelected>>", lambda e: self._recalculate_totals())

        ttk.Label(seller_lf, text="Business Name*:").grid(row=0, column=2, sticky="w", padx=(8, 0))
        self.s_name = ttk.Entry(seller_lf, width=28)
        self.s_name.grid(row=0, column=3, sticky="ew", padx=4, pady=2)

        ttk.Label(seller_lf, text="Seller GSTIN:").grid(row=1, column=0, sticky="w")
        self.s_gstin = ttk.Entry(seller_lf, width=24)
        self.s_gstin.grid(row=1, column=1, sticky="w", padx=4, pady=2)
        self.s_gstin.bind("<KeyRelease>", self._on_seller_gstin_change)

        ttk.Label(seller_lf, text="Seller State*:").grid(row=1, column=2, sticky="w", padx=(8, 0))
        self.s_state = ttk.Combobox(seller_lf, values=INDIAN_STATES, state="readonly", width=26)
        self.s_state.set("29-Karnataka")
        self.s_state.grid(row=1, column=3, sticky="ew", padx=4, pady=2)
        self.s_state.bind("<<ComboboxSelected>>", lambda e: self._recalculate_totals())

        ttk.Label(seller_lf, text="Address*:").grid(row=2, column=0, sticky="w")
        self.s_addr = ttk.Entry(seller_lf, width=60)
        self.s_addr.grid(row=2, column=1, columnspan=3, sticky="ew", padx=4, pady=2)

        ttk.Label(seller_lf, text="Phone:").grid(row=3, column=0, sticky="w")
        self.s_phone = ttk.Entry(seller_lf, width=24)
        self.s_phone.grid(row=3, column=1, sticky="w", padx=4, pady=2)

        ttk.Label(seller_lf, text="UPI ID (QR):").grid(row=3, column=2, sticky="w", padx=(8, 0))
        self.s_upi = ttk.Entry(seller_lf, width=28)
        self.s_upi.grid(row=3, column=3, sticky="ew", padx=4, pady=2)

        ttk.Label(seller_lf, text="Bank Details:").grid(row=4, column=0, sticky="w")
        self.s_bank = ttk.Entry(seller_lf, width=42)
        self.s_bank.grid(row=4, column=1, columnspan=2, sticky="ew", padx=4, pady=2)
        
        ttk.Label(seller_lf, text="Footer Note:").grid(row=5, column=0, sticky="w")
        self.s_footer = ttk.Entry(seller_lf, width=60)
        self.s_footer.insert(0, "Thank you for your business! Visit again!")
        self.s_footer.grid(row=5, column=1, columnspan=3, sticky="ew", padx=4, pady=2)

        btn_box = ttk.Frame(seller_lf)
        btn_box.grid(row=4, column=3, sticky="e", padx=4)
        ttk.Button(btn_box, text="Logo...", command=self._pick_logo, width=8).pack(side="left", padx=2)
        ttk.Button(btn_box, text="Save Profile", command=self._save_profile, width=12).pack(side="left")
        seller_lf.columnconfigure(3, weight=1)

        # Invoice & Buyer Details
        inv_lf = ttk.LabelFrame(top_pane, text="Invoice & Buyer Details", padding=8)
        inv_lf.pack(side="right", fill="both", expand=True)

        ttk.Label(inv_lf, text="Invoice No (Auto):").grid(row=0, column=0, sticky="w")
        self.inv_no = ttk.Entry(inv_lf, width=22, state="readonly")
        self.inv_no.grid(row=0, column=1, sticky="w", padx=4, pady=2)

        ttk.Label(inv_lf, text="Date (YYYY-MM-DD):").grid(row=0, column=2, sticky="w", padx=(6, 0))
        self.inv_date = ttk.Entry(inv_lf, width=16)
        self.inv_date.insert(0, date.today().isoformat())
        self.inv_date.grid(row=0, column=3, sticky="w", padx=4, pady=2)
        self.inv_date.bind("<FocusOut>", lambda e: self.refresh_next_invoice_number())

        ttk.Label(inv_lf, text="Saved Buyer:").grid(row=1, column=0, sticky="w")
        self.cust_cb = ttk.Combobox(inv_lf, values=sorted(self.saved_customers.keys()), width=22)
        self.cust_cb.grid(row=1, column=1, sticky="ew", padx=4, pady=2)
        self.cust_cb.bind("<<ComboboxSelected>>", self._on_select_customer)

        ttk.Button(inv_lf, text="Save Buyer", command=self._save_customer, width=11).grid(row=1, column=2, padx=4)
        self.rcm_var = tk.StringVar(value="No")
        ttk.Checkbutton(inv_lf, text="Reverse Charge", variable=self.rcm_var, onvalue="Yes", offvalue="No").grid(
            row=1, column=3, sticky="w"
        )

        ttk.Label(inv_lf, text="Buyer Name*:").grid(row=2, column=0, sticky="w")
        self.b_name = ttk.Entry(inv_lf, width=24)
        self.b_name.grid(row=2, column=1, sticky="ew", padx=4, pady=2)

        ttk.Label(inv_lf, text="Buyer GSTIN:").grid(row=2, column=2, sticky="w", padx=(6, 0))
        self.b_gstin = ttk.Entry(inv_lf, width=20)
        self.b_gstin.grid(row=2, column=3, sticky="ew", padx=4, pady=2)
        self.b_gstin.bind("<KeyRelease>", self._on_buyer_gstin_change)

        ttk.Label(inv_lf, text="Buyer Mobile*:").grid(row=3, column=0, sticky="w")
        self.b_phone = ttk.Entry(inv_lf, width=24)
        self.b_phone.grid(row=3, column=1, sticky="ew", padx=4, pady=2)
        self.b_phone.bind("<KeyRelease>", self._on_buyer_phone_change) 

        ttk.Label(inv_lf, text="Buyer Address:").grid(row=3, column=2, sticky="w", padx=(6, 0))
        self.b_addr = ttk.Entry(inv_lf, width=26)
        self.b_addr.grid(row=3, column=3, sticky="ew", padx=4, pady=2)

        ttk.Label(inv_lf, text="Place of Supply*:").grid(row=4, column=0, sticky="w")
        self.pos_cb = ttk.Combobox(inv_lf, values=INDIAN_STATES, state="readonly", width=26)
        self.pos_cb.set("29-Karnataka")
        self.pos_cb.grid(row=4, column=1, columnspan=2, sticky="ew", padx=4, pady=2)
        self.pos_cb.bind("<<ComboboxSelected>>", lambda e: self._recalculate_totals())

        self.tax_mode_lbl = ttk.Label(inv_lf, text="Intra-State (CGST + SGST)", foreground="#1a365d", font=("Segoe UI", 9, "bold"))
        self.tax_mode_lbl.grid(row=4, column=3, sticky="e", padx=4)
        ttk.Label(inv_lf, text="Payment Status*:").grid(row=5, column=0, sticky="w")
        self.pay_status_var = tk.StringVar(value="Paid")
        self.pay_status_cb = ttk.Combobox(
            inv_lf, textvariable=self.pay_status_var, state="readonly", width=18,
            values=["Paid", "Unpaid", "Partially Paid"]
        )
        self.pay_status_cb.grid(row=5, column=1, sticky="w", padx=4, pady=2)
        self.pay_status_cb.bind("<<ComboboxSelected>>", self._on_payment_status_change)

        ttk.Label(inv_lf, text="Amount Paid (Rs.):").grid(row=5, column=2, sticky="w", padx=(6, 0))
        self.partial_amt_var = tk.StringVar(value="0")
        self.partial_amt_entry = ttk.Entry(inv_lf, textvariable=self.partial_amt_var, width=16)
        self.partial_amt_entry.grid(row=5, column=3, sticky="w", padx=4, pady=2)
        self.partial_amt_var.trace_add("write", lambda *_: self._recalculate_totals())
        inv_lf.columnconfigure(1, weight=1)
        inv_lf.columnconfigure(3, weight=1)

        # Item Entry Bar (Keyboard-First Flow)
        item_lf = ttk.LabelFrame(main, text="Add / Edit Line Item (Press Enter to Add • Double-Click Row to Edit)", padding=8)
        item_lf.pack(fill="x", pady=4)

        ttk.Label(item_lf, text="Item / Service Description*").grid(row=0, column=0, sticky="w")
        ttk.Label(item_lf, text="HSN/SAC").grid(row=0, column=1, sticky="w", padx=4)
        ttk.Label(item_lf, text="Qty*").grid(row=0, column=2, sticky="w", padx=4)
        ttk.Label(item_lf, text="Unit").grid(row=0, column=3, sticky="w", padx=4)
        ttk.Label(item_lf, text="Rate (Rs.)*").grid(row=0, column=4, sticky="w", padx=4)
        ttk.Label(item_lf, text="Disc %").grid(row=0, column=5, sticky="w", padx=4)
        ttk.Label(item_lf, text="GST %").grid(row=0, column=6, sticky="w", padx=4)

        self.i_desc = ttk.Combobox(item_lf, values=sorted(self.saved_products.keys()), width=34)
        self.i_desc.grid(row=1, column=0, sticky="ew", padx=(0, 4))
        self.i_desc.bind("<<ComboboxSelected>>", self._on_select_product)

        self.i_hsn = ttk.Entry(item_lf, width=11)
        self.i_hsn.grid(row=1, column=1, padx=4)

        self.i_qty = ttk.Entry(item_lf, width=8)
        self.i_qty.insert(0, "1")
        self.i_qty.grid(row=1, column=2, padx=4)

        self.i_unit = ttk.Combobox(item_lf, values=["Nos", "Pcs", "Kg", "Gm", "Ltr", "Mtr", "Box", "Set", "Hrs"], width=7)
        self.i_unit.set("Nos")
        self.i_unit.grid(row=1, column=3, padx=4)

        self.i_rate = ttk.Entry(item_lf, width=12)
        self.i_rate.grid(row=1, column=4, padx=4)

        self.i_disc = ttk.Entry(item_lf, width=8)
        self.i_disc.insert(0, "0")
        self.i_disc.grid(row=1, column=5, padx=4)

        self.i_gst = ttk.Combobox(item_lf, values=["0", "5", "12", "18", "28"], width=6)
        self.i_gst.set("18")
        self.i_gst.grid(row=1, column=6, padx=4)

        self.add_btn = ttk.Button(item_lf, text="+ Add Item", command=self.add_or_update_item, width=13)
        self.add_btn.grid(row=1, column=7, padx=(6, 2))

        self.cancel_edit_btn = ttk.Button(item_lf, text="Cancel", command=self._cancel_edit, width=8)
        self.cancel_edit_btn.grid(row=1, column=8, padx=2)
        self.cancel_edit_btn.grid_remove()

        item_lf.columnconfigure(0, weight=1)

        # Bind Enter key across item entry fields for fast cashier billing
        for widget in (self.i_desc, self.i_hsn, self.i_qty, self.i_unit, self.i_rate, self.i_disc, self.i_gst):
            widget.bind("<Return>", lambda e: self.add_or_update_item())

        # Items Treeview
        tree_frame = ttk.Frame(main)
        tree_frame.pack(fill="both", expand=True, pady=4)

        cols = ("idx", "desc", "hsn", "qty", "unit", "rate", "disc", "taxable", "gst", "total")
        self.tree = ttk.Treeview(tree_frame, columns=cols, show="headings", height=10)
        headings = [
            ("idx", "#", 40), ("desc", "Description", 270), ("hsn", "HSN/SAC", 85),
            ("qty", "Qty", 65), ("unit", "Unit", 60), ("rate", "Rate (Rs.)", 95),
            ("disc", "Disc %", 65), ("taxable", "Taxable (Rs.)", 105),
            ("gst", "GST %", 65), ("total", "Line Total (Rs.)", 110)
        ]
        for col_id, text, w in headings:
            self.tree.heading(col_id, text=text)
            anchor = "w" if col_id == "desc" else ("c" if col_id in ("idx", "hsn", "unit") else "e")
            self.tree.column(col_id, width=w, anchor=anchor)

        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        # Double-click to edit item, Delete key to remove item
        self.tree.bind("<Double-1>", self._on_tree_double_click)
        self.tree.bind("<Delete>", lambda e: self._remove_selected_item())

        # Bottom Controls & Totals Summary
        bottom = ttk.Frame(main)
        bottom.pack(fill="x", pady=(4, 0))

        left_actions = ttk.Frame(bottom)
        left_actions.pack(side="left", fill="y")

        row_btns = ttk.Frame(left_actions)
        row_btns.pack(anchor="w", pady=(0, 6))
        ttk.Button(row_btns, text="Edit Selected", command=self._edit_selected_item).pack(side="left", padx=(0, 4))
        ttk.Button(row_btns, text="Remove Selected", command=self._remove_selected_item).pack(side="left", padx=4)
        ttk.Button(row_btns, text="Clear All Items", command=self._clear_items).pack(side="left", padx=4)
        ttk.Button(row_btns, text="Record Balance Payment", command=self._open_settle_balance_dialog).pack(side="left", padx=(10, 4))

        opt_row = ttk.Frame(left_actions)
        opt_row.pack(anchor="w", pady=2)
        ttk.Label(opt_row, text="Overall Bill Discount % (Pre-Tax):").pack(side="left")
        self.overall_disc_var = tk.StringVar(value="0")
        self.overall_disc_entry = ttk.Entry(opt_row, textvariable=self.overall_disc_var, width=7)
        self.overall_disc_entry.pack(side="left", padx=6)
        self.overall_disc_var.trace_add("write", lambda *_: self._recalculate_totals())

        self.round_off_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opt_row, text="Auto Round-Off", variable=self.round_off_var, command=self._recalculate_totals).pack(side="left", padx=8)

        # Alert / Status Banners
        self.eway_banner = ttk.Label(
            left_actions,
            text="E-Way Bill Alert: Grand Total exceeds Rs. 50,000. E-Way Bill may be required for goods movement.",
            foreground="#b45309",
            font=("Segoe UI", 9, "bold")
        )
        self.qr_warn_banner = ttk.Label(
            left_actions,
            text="",
            foreground="#b91c1c",
            font=("Segoe UI", 9, "bold")
        )
        self.status_lbl = ttk.Label(left_actions, text="Ready.", foreground="#2f855a", font=("Segoe UI", 9))
        self.status_lbl.pack(anchor="w", pady=(6, 0))

        # Totals Panel on Right
        totals_lf = ttk.LabelFrame(bottom, text="Invoice Summary (Pre-Tax Discount Compliant)", padding=8)
        totals_lf.pack(side="right", padx=(10, 0))

        self.lbl_subtotal = ttk.Label(totals_lf, text="Items Subtotal: Rs. 0.00")
        self.lbl_subtotal.grid(row=0, column=0, sticky="e", padx=6)

        self.lbl_ov_disc = ttk.Label(totals_lf, text="Overall Discount: -Rs. 0.00")
        self.lbl_ov_disc.grid(row=1, column=0, sticky="e", padx=6)

        self.lbl_taxable = ttk.Label(totals_lf, text="Net Taxable Value: Rs. 0.00", font=("Segoe UI", 9, "bold"))
        self.lbl_taxable.grid(row=2, column=0, sticky="e", padx=6)

        self.lbl_taxes = ttk.Label(totals_lf, text="CGST: Rs. 0.00 | SGST: Rs. 0.00 | IGST: Rs. 0.00")
        self.lbl_taxes.grid(row=3, column=0, sticky="e", padx=6)

        self.lbl_grand = ttk.Label(totals_lf, text="Grand Total: Rs. 0.00", font=("Segoe UI", 12, "bold"), foreground="#1a365d")
        self.lbl_grand.grid(row=4, column=0, sticky="e", padx=6, pady=(4, 6))

        self.lbl_pay_summary = ttk.Label(
            totals_lf,
            text="Status: Paid | Paid: Rs. 0.00 | Due: Rs. 0.00",
            font=("Segoe UI", 9, "bold"),
            foreground="#166534"
        )
        self.lbl_pay_summary.grid(row=5, column=0, sticky="e", padx=6, pady=(0, 6))

        self.gen_btn = ttk.Button(totals_lf, text="Generate PDF & Log to Excel", command=self.on_generate_clicked)
        self.gen_btn.grid(row=6, column=0, sticky="ew", padx=6, ipady=4)

    def _on_seller_gstin_change(self, _event=None):
        gst = self.s_gstin.get().strip().upper()
        if len(gst) >= 2 and gst[:2] in STATE_CODE_MAP:
            self.s_state.set(STATE_CODE_MAP[gst[:2]])
        self._recalculate_totals()

    def _on_buyer_gstin_change(self, _event=None):
        gst = self.b_gstin.get().strip().upper()
        if len(gst) >= 2 and gst[:2] in STATE_CODE_MAP:
            self.pos_cb.set(STATE_CODE_MAP[gst[:2]])
        self._recalculate_totals()

    def _pick_logo(self):
        path = filedialog.askopenfilename(
            title="Select Business Logo",
            filetypes=[("Image Files", "*.png *.jpg *.jpeg *.bmp")]
        )
        if path:
            self.logo_path = path
            self.status_lbl.config(text=f"Logo selected: {Path(path).name}", foreground="#2b6cb0")

    def _load_profile_into_ui(self):
        p = self.profile
        if not p:
            return
        self.scheme_var.set(p.get("scheme_type", "Regular GST"))
        self.s_name.insert(0, p.get("seller_name", ""))
        self.s_gstin.insert(0, p.get("seller_gstin", ""))
        self.s_state.set(p.get("seller_state", "29-Karnataka"))
        self.s_addr.insert(0, p.get("seller_address", ""))
        self.s_phone.insert(0, p.get("seller_phone", ""))
        self.s_upi.insert(0, p.get("seller_upi", ""))
        self.s_bank.insert(0, p.get("bank_details", ""))
        self.logo_path = p.get("logo_path")
        self.s_footer.delete(0, tk.END)
        self.s_footer.insert(0, p.get("footer_note", "Thank you for your business! Visit again!"))

    def _save_profile(self):
        self.profile.update({
            "scheme_type": self.scheme_var.get(),
            "seller_name": self.s_name.get().strip(),
            "seller_gstin": self.s_gstin.get().strip().upper(),
            "seller_state": self.s_state.get(),
            "seller_address": self.s_addr.get().strip(),
            "seller_phone": self.s_phone.get().strip(),
            "seller_upi": self.s_upi.get().strip(),
            "bank_details": self.s_bank.get().strip(),
            "footer_note": self.s_footer.get().strip(),
            "logo_path": self.logo_path,
        })
        self._save_json(CONFIG_FILE, self.profile)
        self.status_lbl.config(text="Seller profile saved.", foreground="#2f855a")

    def _on_payment_status_change(self, _event=None):
        if self.pay_status_var.get() == "Partially Paid":
            self.partial_amt_entry.config(state="normal")
            self.partial_amt_entry.focus_set()
        else:
            self.partial_amt_var.set("0")
            self.partial_amt_entry.config(state="disabled")
        self._recalculate_totals()

    def refresh_next_invoice_number(self):
        day_stamp = get_date_stamp(self.inv_date.get())
        saved_day = self.profile.get("last_invoice_day", day_stamp)
        seq = int(self.profile.get("last_invoice_seq", 0))
        if saved_day != day_stamp:
            seq = 0
        next_seq = seq + 1
        self.inv_no.config(state="normal")
        self.inv_no.delete(0, tk.END)
        self.inv_no.insert(0, f"INV-{day_stamp}-{next_seq:04d}")
        self.inv_no.config(state="readonly")

    def _increment_invoice_sequence(self):
        day_stamp = get_date_stamp(self.inv_date.get())
        saved_day = self.profile.get("last_invoice_day", day_stamp)
        seq = int(self.profile.get("last_invoice_seq", 0))
        if saved_day != day_stamp:
            seq = 0
        self.profile["last_invoice_day"] = day_stamp
        self.profile["last_invoice_seq"] = seq + 1
        self._save_json(CONFIG_FILE, self.profile)


    def _save_customer(self):
        name = self.b_name.get().strip()
        raw_phone = re.sub(r"[\s\-()]+", "", self.b_phone.get().strip())
        if raw_phone.startswith("+91"):
            raw_phone = raw_phone[3:]
        elif raw_phone.startswith("91") and len(raw_phone) == 12:
            raw_phone = raw_phone[2:]

        if not name or not re.match(r"^[6-9][0-9]{9}$", raw_phone):
            messagebox.showwarning("Invalid Buyer Details", "Enter a Buyer Name and a valid 10-digit Indian mobile number before saving.")
            return

        self.saved_customers[name] = {
            "phone": raw_phone,
            "gstin": self.b_gstin.get().strip().upper(),
            "address": self.b_addr.get().strip(),
            "pos": self.pos_cb.get(),
        }
        self._save_json(CUSTOMERS_FILE, self.saved_customers)
        self.cust_cb["values"] = sorted(self.saved_customers.keys())
        self.status_lbl.config(text=f"Saved customer '{name}' ({raw_phone}).", foreground="#2f855a")

    def _on_select_customer(self, _event=None):
        name = self.cust_cb.get()
        data = self.saved_customers.get(name)
        if not data:
            return
        self.b_name.delete(0, tk.END)
        self.b_name.insert(0, name)
        self.b_phone.delete(0, tk.END)                   
        self.b_phone.insert(0, data.get("phone", ""))  
        self.b_gstin.delete(0, tk.END)
        self.b_gstin.insert(0, data.get("gstin", ""))
        self.b_addr.delete(0, tk.END)
        self.b_addr.insert(0, data.get("address", ""))
        if data.get("pos") in INDIAN_STATES:
            self.pos_cb.set(data["pos"])
        self._recalculate_totals()
        
    def _on_buyer_phone_change(self, _event=None):
        raw = re.sub(r"[\s\-()]+", "", self.b_phone.get().strip())
        if raw.startswith("+91"):
            raw = raw[3:]
        elif raw.startswith("91") and len(raw) == 12:
            raw = raw[2:]

        if len(raw) != 10:
            return

        for cust_name, data in self.saved_customers.items():
            if data.get("phone") == raw:
                self.cust_cb.set(cust_name)
                self.b_name.delete(0, tk.END)
                self.b_name.insert(0, cust_name)
                self.b_gstin.delete(0, tk.END)
                self.b_gstin.insert(0, data.get("gstin", ""))
                self.b_addr.delete(0, tk.END)
                self.b_addr.insert(0, data.get("address", ""))
                if data.get("pos") in INDIAN_STATES:
                    self.pos_cb.set(data["pos"])
                self._recalculate_totals()
                self.status_lbl.config(text=f"Loaded saved customer '{cust_name}' ({raw}).", foreground="#2b6cb0")
                break

    def _on_select_product(self, _event=None):
        desc = self.i_desc.get()
        prod = self.saved_products.get(desc)
        if not prod:
            return
        self.i_hsn.delete(0, tk.END)
        self.i_hsn.insert(0, prod.get("hsn", ""))
        self.i_unit.set(prod.get("unit", "Nos"))
        self.i_rate.delete(0, tk.END)
        self.i_rate.insert(0, str(prod.get("rate", 0)))
        self.i_gst.set(str(prod.get("gst", 18)))

    def add_or_update_item(self):
        try:
            item = LineItem(
                description=self.i_desc.get().strip(),
                hsn_sac=self.i_hsn.get().strip(),
                quantity=float(self.i_qty.get() or 0),
                unit=self.i_unit.get().strip() or "Nos",
                rate=float(self.i_rate.get() or 0),
                discount_pct=float(self.i_disc.get() or 0),
                gst_rate=float(self.i_gst.get() or 0),
            )
        except (ValueError, ValidationError) as exc:
            messagebox.showerror("Invalid Item", str(exc))
            return

        # Auto-cache item to saved_products.json for fast autocomplete
        self.saved_products[item.description] = {
            "hsn": item.hsn_sac,
            "unit": item.unit,
            "rate": item.rate,
            "gst": item.gst_rate,
        }
        self._save_json(PRODUCTS_FILE, self.saved_products)
        self.i_desc["values"] = sorted(self.saved_products.keys())

        if self.editing_index is not None:
            self.items[self.editing_index] = item
            self.editing_index = None
            self.add_btn.config(text="+ Add Item")
            self.cancel_edit_btn.grid_remove()
            self.status_lbl.config(text="Line item updated.", foreground="#2b6cb0")
        else:
            self.items.append(item)
            self.status_lbl.config(text=f"Added '{item.description}'.", foreground="#2f855a")

        self._clear_item_inputs()
        self._refresh_tree()
        self._recalculate_totals()
        self.i_desc.focus_set()

    def _clear_item_inputs(self):
        self.i_desc.set("")
        self.i_hsn.delete(0, tk.END)
        self.i_qty.delete(0, tk.END)
        self.i_qty.insert(0, "1")
        self.i_rate.delete(0, tk.END)
        self.i_disc.delete(0, tk.END)
        self.i_disc.insert(0, "0")

    def _on_tree_double_click(self, _event=None):
        self._edit_selected_item()

    def _edit_selected_item(self):
        sel = self.tree.selection()
        if not sel:
            return
        idx = self.tree.index(sel[0])
        item = self.items[idx]
        self.editing_index = idx

        self.i_desc.set(item.description)
        self.i_hsn.delete(0, tk.END)
        self.i_hsn.insert(0, item.hsn_sac)
        self.i_qty.delete(0, tk.END)
        self.i_qty.insert(0, f"{item.quantity:g}")
        self.i_unit.set(item.unit)
        self.i_rate.delete(0, tk.END)
        self.i_rate.insert(0, f"{item.rate:g}")
        self.i_disc.delete(0, tk.END)
        self.i_disc.insert(0, f"{item.discount_pct:g}")
        self.i_gst.set(f"{item.gst_rate:g}")

        self.add_btn.config(text="Update Item")
        self.cancel_edit_btn.grid()
        self.i_desc.focus_set()
        self.status_lbl.config(text=f"Editing row #{idx + 1}...", foreground="#b45309")

    def _cancel_edit(self):
        self.editing_index = None
        self.add_btn.config(text="+ Add Item")
        self.cancel_edit_btn.grid_remove()
        self._clear_item_inputs()
        self.status_lbl.config(text="Edit cancelled.", foreground="#4a5568")

    def _remove_selected_item(self):
        sel = self.tree.selection()
        if not sel:
            return
        idx = self.tree.index(sel[0])
        del self.items[idx]
        if self.editing_index == idx:
            self._cancel_edit()
        self._refresh_tree()
        self._recalculate_totals()

    def _clear_items(self):
        self.items.clear()
        self._cancel_edit()
        self._refresh_tree()
        self._recalculate_totals()

    def _refresh_tree(self):
        for row in self.tree.get_children():
            self.tree.delete(row)
        is_tax = self.scheme_var.get() == "Regular GST" and len(self.s_gstin.get().strip()) > 0
        for idx, it in enumerate(self.items, start=1):
            gst_disp = f"{it.gst_rate:g}%" if is_tax else "0%"
            line_tot = it.total if is_tax else it.taxable_value
            self.tree.insert("", "end", values=(
                idx, it.description, it.hsn_sac or "-", f"{it.quantity:g}", it.unit,
                f"{it.rate:,.2f}", f"{it.discount_pct:g}%", f"{it.taxable_value:,.2f}",
                gst_disp, f"{line_tot:,.2f}"
            ))

    def _recalculate_totals(self):
        self._refresh_tree()
        is_intra = self.s_state.get() == self.pos_cb.get()
        is_tax = self.scheme_var.get() == "Regular GST" and len(self.s_gstin.get().strip()) > 0
        if not is_tax:
            self.tax_mode_lbl.config(text="No GST Charged (Exempt / Unreg)", foreground="#4a5568")
        elif is_intra:
            self.tax_mode_lbl.config(text="Intra-State (CGST + SGST)", foreground="#1a365d")
        else:
            self.tax_mode_lbl.config(text="Inter-State (IGST)", foreground="#2b6cb0")

        try:
            ov_disc = float(self.overall_disc_var.get() or 0)
            ov_disc = max(0.0, min(100.0, ov_disc))
        except ValueError:
            ov_disc = 0.0

        status = self.pay_status_var.get()
        try:
            partial_val = max(0.0, float(self.partial_amt_var.get() or 0))
        except ValueError:
            partial_val = 0.0

        if not self.items:
            self.lbl_subtotal.config(text="Items Subtotal: Rs. 0.00")
            self.lbl_ov_disc.config(text="Overall Discount: -Rs. 0.00")
            self.lbl_taxable.config(text="Net Taxable Value: Rs. 0.00")
            self.lbl_taxes.config(text="CGST: Rs. 0.00 | SGST: Rs. 0.00 | IGST: Rs. 0.00")
            self.lbl_grand.config(text="Grand Total: Rs. 0.00")
            self.lbl_pay_summary.config(text=f"Status: {status} | Paid: Rs. 0.00 | Due: Rs. 0.00")
            self.eway_banner.pack_forget()
            self.qr_warn_banner.pack_forget()
            return

        # Build lightweight preview model for exact math consistency
        try:
            preview = GSTInvoice.model_construct(
                scheme_type=self.scheme_var.get(),
                seller_name=self.s_name.get().strip() or "Preview",
                seller_gstin=self.s_gstin.get().strip().upper() if (len(self.s_gstin.get().strip()) == 15 and self.scheme_var.get() == "Regular GST") else "",
                seller_address=self.s_addr.get().strip() or "Preview",
                seller_state=self.s_state.get(),
                seller_upi=self.s_upi.get().strip(),
                invoice_number=self.inv_no.get().strip() or "INV-20260101-0001",
                invoice_date=self.inv_date.get().strip() or date.today().isoformat(),
                auto_round_off=self.round_off_var.get(),
                overall_discount_pct=ov_disc,
                payment_status=status,
                partial_paid_amount=partial_val,
                buyer_name=self.b_name.get().strip() or "Preview",
                buyer_phone=self.b_phone.get().strip() or "9999999999",
                buyer_gstin="",
                place_of_supply=self.pos_cb.get(),
                items=self.items,
            )

            self.lbl_subtotal.config(text=f"Items Subtotal: {format_inr(preview.subtotal_before_overall_discount)}")
            self.lbl_ov_disc.config(text=f"Overall Discount ({ov_disc:g}%): -{format_inr(preview.overall_discount_amount)}")
            self.lbl_taxable.config(text=f"Net Taxable Value: {format_inr(preview.total_taxable)}")
            self.lbl_taxes.config(
                text=f"CGST: {format_inr(preview.cgst)} | SGST: {format_inr(preview.sgst)} | IGST: {format_inr(preview.igst)}"
            )
            self.lbl_grand.config(text=f"Grand Total: {format_inr(preview.grand_total)}")

            pay_color = "#166534" if status == "Paid" else ("#b45309" if status == "Partially Paid" else "#b91c1c")
            self.lbl_pay_summary.config(
                text=f"Status: {status} | Paid: {format_inr(preview.effective_amount_paid)} | Due: {format_inr(preview.balance_due)}",
                foreground=pay_color
            )

            if preview.grand_total > 50000:
                self.eway_banner.pack(anchor="w", pady=(4, 0))
            else:
                self.eway_banner.pack_forget()

            upi_uri = build_upi_uri(preview)
            if upi_uri and len(upi_uri.encode("utf-8")) > 271:
                self.qr_warn_banner.config(
                    text=f"QR Warning: UPI link is {len(upi_uri)} chars (max 271). Shorten Business Name or Invoice No."
                )
                self.qr_warn_banner.pack(anchor="w", pady=(2, 0))
            else:
                self.qr_warn_banner.pack_forget()
        except Exception:
            pass

    def on_generate_clicked(self):
        self.refresh_next_invoice_number()
        try:
            partial_amt = float(self.partial_amt_var.get() or 0) if self.pay_status_var.get() == "Partially Paid" else 0.0
            inv = GSTInvoice(
                scheme_type=self.scheme_var.get(),
                seller_name=self.s_name.get().strip(),
                seller_gstin=self.s_gstin.get().strip().upper(),
                seller_address=self.s_addr.get().strip(),
                seller_state=self.s_state.get(),
                seller_phone=self.s_phone.get().strip(),
                seller_upi=self.s_upi.get().strip(),
                bank_details=self.s_bank.get().strip(),
                footer_note=self.s_footer.get().strip(),
                logo_path=self.logo_path,
                invoice_number=self.inv_no.get().strip(),
                invoice_date=self.inv_date.get().strip(),
                reverse_charge=self.rcm_var.get(),
                auto_round_off=self.round_off_var.get(),
                overall_discount_pct=float(self.overall_disc_var.get() or 0),
                buyer_name=self.b_name.get().strip(),
                buyer_phone=self.b_phone.get().strip(),
                buyer_gstin=self.b_gstin.get().strip().upper(),
                buyer_address=self.b_addr.get().strip(),
                place_of_supply=self.pos_cb.get(),
                payment_status=self.pay_status_var.get(),
                partial_paid_amount=partial_amt,
                items=self.items,
            )
        except (ValueError, ValidationError) as exc:
            messagebox.showerror("Validation Error", str(exc))
            return

        self.gen_btn.config(state="disabled")
        self.status_lbl.config(text="Generating PDF invoice...", foreground="#2b6cb0")

        def worker():
            try:
                OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                safe_no = re.sub(r"[^A-Za-z0-9_-]+", "_", inv.invoice_number)
                pdf_path = OUTPUT_DIR / f"{safe_no}.pdf"
                qr_warn = generate_pdf_fpdf2(inv, pdf_path)
                self.root.after(0, lambda: self._on_pdf_ready(inv, pdf_path, qr_warn))
            except Exception as err:
                self.root.after(0, lambda: self._on_generation_error(err))

        threading.Thread(target=worker, daemon=True).start()

    def _on_pdf_ready(self, inv: GSTInvoice, pdf_path: Path, qr_warn: Optional[str]):
        # Save to Excel with explicit PermissionError retry loop if Excel is currently open
        while True:
            try:
                append_to_excel_register(inv, pdf_path, EXCEL_FILE)
                break
            except PermissionError:
                retry = messagebox.askretrycancel(
                    "Excel File Locked",
                    f"'{EXCEL_FILE.name}' is currently open in Microsoft Excel.\n\n"
                    "Please close Excel and click Retry to log this invoice."
                )
                if not retry:
                    self.status_lbl.config(
                        text=f"PDF saved ({pdf_path.name}), but Excel log skipped.",
                        foreground="#b45309"
                    )
                    self.gen_btn.config(state="normal")
                    self._open_file(pdf_path)
                    return

        self._increment_invoice_sequence()
        
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        snap_path = SNAPSHOT_DIR / f"{pdf_path.stem}.json"
        snap_path.write_text(inv.model_dump_json(indent=2), encoding="utf-8")
        
        self.refresh_next_invoice_number()
        self.gen_btn.config(state="normal")

        msg = f"Generated {pdf_path.name} & logged to {EXCEL_FILE.name}."
        if qr_warn:
            msg += f" (Note: {qr_warn})"
        self.status_lbl.config(text=msg, foreground="#2f855a")
        self._open_file(pdf_path)

    def _on_generation_error(self, err: Exception):
        self.gen_btn.config(state="normal")
        self.status_lbl.config(text="Failed to generate PDF.", foreground="#b91c1c")
        messagebox.showerror("Generation Error", str(err))

    def _open_settle_balance_dialog(self):
        try:
            pending = get_pending_invoices_from_excel(EXCEL_FILE)
        except PermissionError:
            messagebox.showerror("Excel Locked", f"Close '{EXCEL_FILE.name}' first so pending invoices can be loaded.")
            return
        except Exception as exc:
            messagebox.showerror("Error", f"Could not read Excel register:\n{exc}")
            return

        if not pending:
            messagebox.showinfo("All Settled", "No Unpaid or Partially Paid invoices found in the Excel register!")
            return

        dlg = tk.Toplevel(self.root)
        dlg.title("Record Balance Payment")
        dlg.geometry("500x260")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="Select Pending Invoice:", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, sticky="w", pady=(0, 4))
        choices = [
            f"{p['inv_no']} | {p['buyer']} | Due: {format_inr(p['balance'])} ({p['status']})"
            for p in pending
        ]
        sel_var = tk.StringVar(value=choices[0])
        cb = ttk.Combobox(frm, textvariable=sel_var, values=choices, state="readonly", width=62)
        cb.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 10))

        info_lbl = ttk.Label(frm, text="", foreground="#1a365d", font=("Segoe UI", 9))
        info_lbl.grid(row=2, column=0, columnspan=2, sticky="w", pady=(0, 10))

        ttk.Label(frm, text="Additional Amount Received (Rs.):").grid(row=3, column=0, sticky="w")
        pay_var = tk.StringVar()
        pay_entry = ttk.Entry(frm, textvariable=pay_var, width=20)
        pay_entry.grid(row=3, column=1, sticky="w", padx=6)

        def on_invoice_pick(_event=None):
            idx = cb.current()
            if idx < 0:
                return
            item = pending[idx]
            info_lbl.config(
                text=f"Date: {item['date']}  |  Grand Total: {format_inr(item['grand_total'])}  |  Already Paid: {format_inr(item['paid'])}"
            )
            pay_var.set(f"{item['balance']:.2f}")
            pay_entry.focus_set()
            pay_entry.select_range(0, tk.END)

        cb.bind("<<ComboboxSelected>>", on_invoice_pick)
        on_invoice_pick()

        def save_payment():
            idx = cb.current()
            if idx < 0:
                return
            item = pending[idx]
            try:
                add_amt = round(float(pay_var.get() or 0), 2)
            except ValueError:
                messagebox.showerror("Invalid Amount", "Enter a valid numeric payment amount.", parent=dlg)
                return

            if add_amt <= 0 or add_amt > item["balance"]:
                messagebox.showerror(
                    "Invalid Amount",
                    f"Amount must be greater than Rs. 0.00 and at most {format_inr(item['balance'])}.",
                    parent=dlg,
                )
                return

            try:
                res = update_invoice_payment_in_excel(EXCEL_FILE, item["row"], add_amt)
            except PermissionError:
                messagebox.showerror(
                    "Excel File Locked",
                    f"'{EXCEL_FILE.name}' is open in Excel. Close it and click Save again.",
                    parent=dlg,
                )
                return
                
            pdf_msg = ""
            pdf_name = res.get("pdf_file", "")
            if pdf_name:
                pdf_path = OUTPUT_DIR / pdf_name
                snap_path = SNAPSHOT_DIR / f"{pdf_path.stem}.json"
                if snap_path.exists():
                    try:
                        inv_data = json.loads(snap_path.read_text(encoding="utf-8"))
                        inv_data["payment_status"] = res["status"]
                        inv_data["partial_paid_amount"] = res["paid"] if res["status"] == "Partially Paid" else 0.0
                        updated_inv = GSTInvoice(**inv_data)
                        generate_pdf_fpdf2(updated_inv, pdf_path)
                        snap_path.write_text(updated_inv.model_dump_json(indent=2), encoding="utf-8")
                        pdf_msg = f" & regenerated {pdf_name}"
                        self._open_file(pdf_path)
                    except PermissionError:
                        messagebox.showwarning(
                            "PDF Locked",
                            f"Excel was updated, but '{pdf_name}' is open in a PDF viewer. Close it to overwrite the PDF.",
                            parent=dlg,
                        )

            self.status_lbl.config(
                text=f"Updated {item['inv_no']}: Status={res['status']}, Paid={format_inr(res['paid'])}, Due={format_inr(res['balance'])}.",
                foreground="#2f855a",
            )
            dlg.destroy()

        btn_frm = ttk.Frame(frm)
        btn_frm.grid(row=4, column=0, columnspan=2, sticky="e", pady=(18, 0))
        ttk.Button(btn_frm, text="Save Payment", command=save_payment).pack(side="left", padx=4)
        ttk.Button(btn_frm, text="Cancel", command=dlg.destroy).pack(side="left")
        pay_entry.bind("<Return>", lambda e: save_payment())

    @staticmethod
    def _open_file(path: Path):
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(path))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception:
            pass


if __name__ == "__main__":
    root = tk.Tk()
    app = GSTInvoiceApp(root)
    root.mainloop()