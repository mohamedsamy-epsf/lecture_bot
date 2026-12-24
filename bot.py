#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
بوت تليجرام: تسجيل محاضرة  ->  مذكرة PDF عربية منظمة.

بيشتغل كده:
  1) تبعتله ملف صوتي (mp3 / m4a / wav / ogg / oga / opus / aac / flac / aiff / webm).
  2) الملف بيترفع على Gemini Files API.
  3) Gemini يفرّغ المحاضرة ويطلع منها المذكرة (JSON).
  4) البوت يرسم المذكرة PDF عربي RTL ويرجعهالك.

التشغيل:
  pip install -r requirements.txt
  python bot.py

الإعدادات: من متغيرات البيئة، أو من ملف config.env جنب الملف، أو من السطرين اللي تحت.
"""

import os
import re
import sys
import json
import time
import signal
import asyncio
import shutil
import tempfile
import threading
import traceback
import datetime
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# ============================================================
#  عدّل السطرين دول (أو حط القيم في config.env أو في متغيرات البيئة)
# ============================================================
BOT_TOKEN = ""        # توكن البوت من BotFather
GEMINI_API_KEY = ""   # المفتاح من Google AI Studio
# ============================================================

# الموديل. لو طلعلك خطأ 429 (الحد المجاني)، جرّب موديل تاني من اللي تحت.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
FALLBACK_MODELS = [GEMINI_MODEL, "gemini-3.6-flash", "gemini-3.8-flash"]
# بدائل مجانية على الـ free tier وقت كتابة الملف:
#   gemini-3.8-flash  |  gemini-3.6-flash  |  gemini-3.5-flash-lite  |  gemini-helium

# سيرفر Bot API محلي (اختياري): لو BOT_API_ROOT مضبوط (مثل http://127.0.0.1:8081)
# البوت بيشتغل على السيرفر المحلي وحد التنزيل بيبقى 2000 ميجا بدل 20.
# من غيره بيشتغل على api.telegram.org العادي زي ما هو.
BOT_API_ROOT = os.getenv("BOT_API_ROOT", "").rstrip("/")
MAX_TELEGRAM_MB = 2000 if BOT_API_ROOT else 20
MAX_UPLOAD_MB = 2000          # أقصى حجم ملف في Files API

# ============================================================
#  قراءة الإعدادات
# ============================================================

def _read_env_file():
    """يقرأ config.env لو موجود (سطر لكل متغير: NAME=value)."""
    data = {}
    p = BASE_DIR / "config.env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip().strip('"').strip("'")
    return data


_ENV_FILE = _read_env_file()


def cfg(name, default=""):
    v = os.getenv(name)
    if v and v.strip():
        return v.strip()
    if _ENV_FILE.get(name):
        return _ENV_FILE[name]
    return default


BOT_TOKEN = cfg("BOT_TOKEN", BOT_TOKEN)
GEMINI_API_KEY = cfg("GEMINI_API_KEY", GEMINI_API_KEY)
GEMINI_MODEL = cfg("GEMINI_MODEL", GEMINI_MODEL)


# ============================================================
#  الخطوط + تجهيز العربي للطباعة
# ============================================================

FONT_DIR = BASE_DIR / "fonts"

# Amiri من Google Fonts (مفتوح المصدر، بيغطي كل أشكال الحروف العربية)
AMIRI_URLS = {
    "Amiri-Regular.ttf": "https://github.com/google/fonts/raw/main/ofl/amiri/Amiri-Regular.ttf",
    "Amiri-Bold.ttf": "https://github.com/google/fonts/raw/main/ofl/amiri/Amiri-Bold.ttf",
}

# خطوط موجودة أصلاً على لينكس/ماك/ويندوز، بنستخدمها لو موجودة قبل ما ننزّل أي حاجة
SYSTEM_FONTS = {
    "regular": [
        "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf",
        "/usr/share/fonts/truetype/amiri/Amiri-Regular.ttf",
        "/System/Library/Fonts/Supplemental/GeezaPro.ttc",
        "C:/Windows/Fonts/arial.ttf",
    ],
    "bold": [
        "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf",
        "/usr/share/fonts/truetype/amiri/Amiri-Bold.ttf",
        "/System/Library/Fonts/Supplemental/GeezaProBold.ttc",
        "C:/Windows/Fonts/arialbd.ttf",
    ],
}


def _download_fonts():
    FONT_DIR.mkdir(parents=True, exist_ok=True)
    for name, url in AMIRI_URLS.items():
        dest = FONT_DIR / name
        if dest.exists() and dest.stat().st_size > 50000:
            continue
        print(f"[fonts] بننزّل {name} ...")
        urllib.request.urlretrieve(url, dest)


def _font_ok(path):
    """هل الخط ده بيغطي العربي المتصل + الحروف اللاتينية؟ (Noto Naskh مثلاً مفيهوش لاتيني)."""
    try:
        from reportlab.pdfbase.ttfonts import TTFontFile
        face = TTFontFile(path)
        need = [ord(c) for c in "Dgkw0123456789:.,-()%|/"] + [0xFEDF, 0xFEE3, 0xFEFB]
        return all(c in face.charToGlyph for c in need)
    except Exception:  # noqa: BLE001
        return False


def resolve_fonts():
    """يرجّع (مسار الخط العادي، مسار الخط العريض)، بيفضّل Amiri لأنه بيغطي لاتيني + عربي."""
    pairs = [(str(FONT_DIR / "Amiri-Regular.ttf"), str(FONT_DIR / "Amiri-Bold.ttf"))]
    pairs += list(zip(SYSTEM_FONTS["regular"], SYSTEM_FONTS["bold"]))
    for reg, bold in pairs:
        if os.path.exists(reg) and os.path.exists(bold) and _font_ok(reg) and _font_ok(bold):
            return reg, bold
    _download_fonts()
    return str(FONT_DIR / "Amiri-Regular.ttf"), str(FONT_DIR / "Amiri-Bold.ttf")


# ============================================================
#  PDF عربي (RTL)
# ============================================================
# ملاحظة مهمة: ReportLab مابيعرفش يشكّل العربي لوحده. عشان كده بنعمل حاجتين:
#   1) arabic_reshaper بيحوّل الحروف لأشكالها المتصلة (presentation forms).
#   2) python-bidi بيرتّب السطر من اليمين للشمال.
# ولازم الخط يكون فيه الـ presentation forms، عشان كده Amiri/Noto Naskh.

from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
import arabic_reshaper
from bidi.algorithm import get_display

PAGE_W, PAGE_H = A4
MARGIN = 46
BOTTOM = 60

NAVY = (0.09, 0.20, 0.40)
AMBER = (0.94, 0.65, 0.13)
GREY = (0.42, 0.42, 0.42)
INK = (0.13, 0.13, 0.13)

FONT = "NoteFont"
FONT_B = "NoteFontBold"
_fonts_ready = False


def setup_fonts():
    """تسجيل الخطوط عند ReportLab (مرة واحدة)."""
    global _fonts_ready
    if _fonts_ready:
        return
    reg, bold = resolve_fonts()
    pdfmetrics.registerFont(TTFont(FONT, reg))
    pdfmetrics.registerFont(TTFont(FONT_B, bold))
    _fonts_ready = True


BAD_CHARS = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0000FE0F\U00002B00-\U00002BFF"
    "\U00002190-\U000021FF\U0000FFFD]")


def clean_text(text):
    """شيل الإيموجي والرموز اللي خط الـPDF مش بيغطيها (بتطلع مربعات)."""
    return BAD_CHARS.sub("", "" if text is None else str(text))


def shape(text, base="R"):
    """تشكيل + ترتيب السطر. base='R' للعربي، و'L' للأرقام/الإنجليزي لوحده."""
    text = clean_text(text)
    if not text.strip():
        return ""
    return get_display(arabic_reshaper.reshape(text), base_dir=base)


AR_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")


def ar_num(n):
    """أرقام عربية-هندية."""
    return str(n).translate(AR_DIGITS)


def wrap_text(text, font, size, max_w):
    """تقسيم النص لسطور بحيث كل سطر يدخل في العرض المتاح."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        return []
    words = text.split(" ")
    lines, cur = [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if pdfmetrics.stringWidth(shape(trial), font, size) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


WEEKDAYS_AR = ["الاتنين", "التلات", "الأربع", "الخميس", "الجمعة", "السبت", "الأحد"]
MONTHS_AR = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
             "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]


def today_ar():
    d = datetime.date.today()
    return f"{WEEKDAYS_AR[d.weekday()]} {ar_num(d.day)} {MONTHS_AR[d.month - 1]} {ar_num(d.year)}"


class NotePDF:
    """بترسم المذكرة صفحة ورا صفحة، وبتفتح صفحة جديدة لوحدها لما المساحة تخلص."""

    def __init__(self, path, title, subtitle, total_pages=None):
        self.c = canvas.Canvas(str(path), pagesize=A4)
        self.c.setTitle(title or "Lecture note")
        self.path = path
        self.title = title or "مذكرة محاضرة"
        self.subtitle = subtitle or ""
        self.total = total_pages
        self.page = 0
        self._new_page()

    # ---------- إدارة الصفحات ----------
    def _new_page(self):
        if self.page:
            self._footer()
            self.c.showPage()
        self.page += 1
        self.y = PAGE_H - MARGIN
        if self.page == 1:
            self._header()

    def _footer(self):
        self.c.setFont(FONT, 8)
        self.c.setFillColorRGB(*GREY)
        txt = f"صفحة {ar_num(self.page)}" + (f" من {ar_num(self.total)}" if self.total else "")
        self.c.drawCentredString(PAGE_W / 2, MARGIN - 16, shape(txt))

    def _header(self):
        c = self.c
        c.setFillColorRGB(*NAVY)
        c.rect(MARGIN, self.y - 36, PAGE_W - 2 * MARGIN, 36, fill=1, stroke=0)
        size = 14
        while size > 9 and pdfmetrics.stringWidth(shape(self.title), FONT_B, size) > PAGE_W - 2 * MARGIN - 20:
            size -= 0.5
        c.setFillColorRGB(1, 1, 1)
        c.setFont(FONT_B, size)
        c.drawRightString(PAGE_W - MARGIN - 10, self.y - 24, shape(self.title))
        self.y -= 48
        if self.subtitle:
            c.setFillColorRGB(*GREY)
            c.setFont(FONT, 9)
            c.drawRightString(PAGE_W - MARGIN, self.y, shape(self.subtitle))
            self.y -= 12
        c.setStrokeColorRGB(0.85, 0.85, 0.85)
        c.setLineWidth(0.8)
        c.line(MARGIN, self.y, PAGE_W - MARGIN, self.y)
        self.y -= 24

    def _ensure(self, h):
        if self.y - h < BOTTOM:
            self._new_page()

    # ---------- عناصر المذكرة ----------
    def section(self, text):
        self._ensure(56)
        self.y -= 4
        c = self.c
        c.setFillColorRGB(*NAVY)
        c.setFont(FONT_B, 12.5)
        c.drawRightString(PAGE_W - MARGIN, self.y, shape(text))
        w = pdfmetrics.stringWidth(shape(text), FONT_B, 12.5)
        c.setStrokeColorRGB(*AMBER)
        c.setLineWidth(2)
        c.line(PAGE_W - MARGIN, self.y - 8, max(MARGIN, PAGE_W - MARGIN - w), self.y - 8)
        self.y -= 24

    def bullet(self, text, important=False, size=10.8):
        font = FONT_B if important else FONT
        max_w = PAGE_W - 2 * MARGIN - 22
        lines = wrap_text(text, font, size, max_w)
        if not lines:
            return
        lead = size * 1.55
        h = len(lines) * lead + (8 if important else 2)
        self._ensure(h)
        c = self.c
        if important:
            c.setFillColorRGB(0.999, 0.965, 0.875)
            c.roundRect(MARGIN, self.y - h + 6, PAGE_W - 2 * MARGIN, h, 3, fill=1, stroke=0)
            c.setFillColorRGB(*AMBER)
            c.rect(PAGE_W - MARGIN - 2.5, self.y - h + 6, 2.5, h, fill=1, stroke=0)
        y = self.y - (4 if important else 0)
        c.setFillColorRGB(*INK)
        c.setFont(font, size)
        for ln in lines:
            c.drawRightString(PAGE_W - MARGIN - 14, y, shape(ln))
            y -= lead
        c.setFillColorRGB(*(AMBER if important else NAVY))
        c.circle(PAGE_W - MARGIN - 6, self.y - 3.5, 1.9, fill=1, stroke=0)
        self.y = y - (5 if important else 1)

    def stressed_row(self, ts, text):
        size = 10.3
        ts_w = 54
        max_w = PAGE_W - 2 * MARGIN - ts_w - 18
        lines = wrap_text(text, FONT, size, max_w)
        if not lines:
            return
        h = max(len(lines) * size * 1.5, 16) + 8
        self._ensure(h)
        c = self.c
        c.setFillColorRGB(0.955, 0.965, 0.985)
        c.rect(MARGIN, self.y - h + 6, PAGE_W - 2 * MARGIN, h, fill=1, stroke=0)
        c.setFillColorRGB(*NAVY)
        c.setFont(FONT_B, 8.6)
        c.drawString(MARGIN + 7, self.y - 4, shape(ts or "", base="L"))
        y = self.y - 2
        c.setFillColorRGB(*INK)
        c.setFont(FONT, size)
        for ln in lines:
            c.drawRightString(PAGE_W - MARGIN - 8, y, shape(ln))
            y -= size * 1.5
        self.y -= h + 3

    def note_line(self, text):
        """سطر صغير رمادي (زي سطر المصادر)."""
        size = 8.6
        lines = wrap_text(text, FONT, size, PAGE_W - 2 * MARGIN)
        self._ensure(len(lines) * size * 1.5 + 8)
        self.c.setFillColorRGB(*GREY)
        self.c.setFont(FONT, size)
        for ln in lines:
            self.c.drawRightString(PAGE_W - MARGIN, self.y, shape(ln))
            self.y -= size * 1.5



    def close(self):
        self._footer()
        self.c.showPage()
        self.c.save()
        return self.page


def fmt_duration(seconds):
    """تحويل الثواني لنص عربي مفهوم."""
    try:
        seconds = int(seconds or 0)
    except (TypeError, ValueError):
        return ""
    if seconds <= 0:
        return ""
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h:
        return f"ساعة و{ar_num(m)} دقيقة" if m else f"{ar_num(h)} ساعة"
    return f"{ar_num(m)} دقيقة"


EN_FONT = "Helvetica"
EN_FONT_B = "Helvetica-Bold"
EN_FONT_I = "Helvetica-Oblique"


def _rich_words(text):
    """Split **bold** markup into (word, bold) tokens."""
    text = clean_text(text)
    tokens = []
    for i, part in enumerate(re.split(r"\*\*(.+?)\*\*", text)):
        if not part:
            continue
        for w in part.split():
            tokens.append((w, i % 2 == 1))
    return tokens


def _word_font(word, bold):
    if re.search(r"[\u0600-\u06FF]", word):
        setup_fonts()
        return FONT_B if bold else FONT
    return EN_FONT_B if bold else EN_FONT

def _word_disp(word):
    return shape(word) if re.search(r"[\u0600-\u06FF]", word) else word


def _rich_lines(text, size, max_w):
    lines, cur, cur_w = [], [], 0.0
    space = pdfmetrics.stringWidth(" ", EN_FONT, size)
    for word, bold in _rich_words(text):
        w = pdfmetrics.stringWidth(_word_disp(word), _word_font(word, bold), size)
        add = w if not cur else space + w
        if cur and cur_w + add > max_w:
            lines.append(cur)
            cur, cur_w = [(word, bold)], w
        else:
            cur.append((word, bold))
            cur_w += add
    if cur:
        lines.append(cur)
    return lines


class EnglishNotePDF:
    """Lecture note PDF: numbered sections, MCQ POINT boxes, Important Notes."""

    def __init__(self, path, title, total_pages=None):
        self.c = canvas.Canvas(str(path), pagesize=A4)
        self.c.setTitle(title or "Lecture Note")
        self.title = title or "Lecture Note"
        self.total = total_pages
        self.page = 0
        self._new_page(first=True)

    def _new_page(self, first=False):
        if not first:
            self._footer()
            self.c.showPage()
        self.page += 1
        self.y = PAGE_H - MARGIN
        if first:
            self._header()

    def _footer(self):
        self.c.setFont(EN_FONT, 8)
        self.c.setFillColorRGB(*GREY)
        txt = f"Page {self.page}" + (f" of {self.total}" if self.total else "")
        self.c.drawCentredString(PAGE_W / 2, MARGIN - 16, txt)

    def _header(self):
        size = 17
        lines = _rich_lines(self.title, size, PAGE_W - 2 * MARGIN)
        self.c.setFillColorRGB(*NAVY)
        for ln in lines:
            self._draw_rich(ln, PAGE_W / 2, self.y, size, center=True, force_bold=True)
            self.y -= size * 1.25
        self.y -= 2
        self.c.setStrokeColorRGB(*AMBER)
        self.c.setLineWidth(2.2)
        self.c.line(MARGIN, self.y, PAGE_W - MARGIN, self.y)
        self.y -= 26

    def _draw_rich(self, line, x, y, size, center=False, force_bold=False):
        space = pdfmetrics.stringWidth(" ", EN_FONT, size)
        widths = [pdfmetrics.stringWidth(_word_disp(w), _word_font(w, b or force_bold), size)
                  for w, b in line]
        total = sum(widths) + space * max(0, len(line) - 1)
        cx = x - total / 2 if center else x
        for (word, bold), w in zip(line, widths):
            self.c.setFont(_word_font(word, bold or force_bold), size)
            self.c.drawString(cx, y, _word_disp(word))
            cx += w + space

    def _ensure(self, h):
        if self.y - h < BOTTOM:
            self._new_page()

    def section(self, number, heading):
        self._ensure(64)
        self.y -= 6
        self.c.setFillColorRGB(*AMBER)
        self.c.setFont(EN_FONT_B, 15)
        self.c.drawString(MARGIN, self.y, f"{number:02d}")
        self.c.setFillColorRGB(*NAVY)
        self.c.setFont(EN_FONT_B, 13.5)
        self.c.drawString(MARGIN + 34, self.y, clean_text(heading)[:90])
        self.y -= 10
        self.c.setStrokeColorRGB(0.85, 0.85, 0.85)
        self.c.setLineWidth(0.8)
        self.c.line(MARGIN, self.y, PAGE_W - MARGIN, self.y)
        self.y -= 22

    def subheading(self, text):
        self._ensure(34)
        self.c.setFillColorRGB(*NAVY)
        self.c.setFont(EN_FONT_B, 11.5)
        self.c.drawString(MARGIN, self.y, clean_text(text)[:100])
        self.y -= 8
        self.c.setStrokeColorRGB(*AMBER)
        self.c.setLineWidth(1.2)
        w = pdfmetrics.stringWidth(clean_text(text)[:100], EN_FONT_B, 11.5)
        self.c.line(MARGIN, self.y, MARGIN + min(w, PAGE_W - 2 * MARGIN), self.y)
        self.y -= 18

    def paragraph(self, text, size=10.6, bullet=False):
        max_w = PAGE_W - 2 * MARGIN - (16 if bullet else 0)
        lines = _rich_lines(text, size, max_w)
        if not lines:
            return
        lead = size * 1.5
        self._ensure(len(lines) * lead + 6)
        self.c.setFillColorRGB(*INK)
        if bullet:
            self.c.setFillColorRGB(*NAVY)
            self.c.circle(MARGIN + 4, self.y + 3.5, 1.9, fill=1, stroke=0)
            self.c.setFillColorRGB(*INK)
        for ln in lines:
            self._draw_rich(ln, MARGIN + (16 if bullet else 0), self.y, size)
            self.y -= lead
        self.y -= 5

    def mcq_box(self, text):
        size = 10.4
        max_w = PAGE_W - 2 * MARGIN - 24
        lines = _rich_lines(text, size, max_w)
        if not lines:
            return
        lead = size * 1.5
        h = 20 + len(lines) * lead + 10
        self._ensure(h + 8)
        top = self.y + 12
        self.c.setFillColorRGB(0.999, 0.965, 0.875)
        self.c.roundRect(MARGIN, top - h, PAGE_W - 2 * MARGIN, h, 4, fill=1, stroke=0)
        self.c.setFillColorRGB(*AMBER)
        self.c.rect(MARGIN, top - h, 3, h, fill=1, stroke=0)
        self.c.setFont(EN_FONT_B, 9.5)
        self.c.drawString(MARGIN + 12, top - 16, "MCQ POINT")
        self.c.setFillColorRGB(*INK)
        y = top - 16 - lead
        for ln in lines:
            self._draw_rich(ln, MARGIN + 12, y, size)
            y -= lead
        self.y = top - h - 14

    def arabic_box(self, text):
        setup_fonts()
        size = 11
        max_w = PAGE_W - 2 * MARGIN - 24
        lines = wrap_text(text, FONT, size, max_w)
        if not lines:
            return
        lead = size * 1.6
        h = 22 + len(lines) * lead + 10
        self._ensure(h + 8)
        top = self.y + 12
        self.c.setFillColorRGB(0.90, 0.94, 0.99)
        self.c.roundRect(MARGIN, top - h, PAGE_W - 2 * MARGIN, h, 4, fill=1, stroke=0)
        self.c.setFillColorRGB(*NAVY)
        self.c.rect(PAGE_W - MARGIN - 3, top - h, 3, h, fill=1, stroke=0)
        self.c.setFont(FONT_B, 10)
        self.c.drawRightString(PAGE_W - MARGIN - 12, top - 16, shape("الشرح بالعربي"))
        self.c.setFillColorRGB(*INK)
        self.c.setFont(FONT, size)
        y = top - 16 - lead
        for ln in lines:
            self.c.drawRightString(PAGE_W - MARGIN - 12, y, shape(ln))
            y -= lead
        self.y = top - h - 14

    def close(self):
        self._footer()
        self.c.showPage()
        self.c.save()
        return self.page


def _render(note, meta, path, total):
    title = clean_text(note.get("title") or "Lecture Note")
    doc = EnglishNotePDF(path, title, total)
    mcq_all = []
    sections = [x for x in (note.get("sections") or []) if isinstance(x, dict)]
    for i, sec in enumerate(sections[:80], 1):
        heading = str(sec.get("heading") or "").strip()
        if not heading:
            continue
        doc.section(i, heading)
        subs = [x for x in (sec.get("subsections") or []) if isinstance(x, dict)]
        if subs:
            for sub in subs[:8]:
                if str(sub.get("heading") or "").strip():
                    doc.subheading(str(sub["heading"]).strip())
                for pt in (sub.get("points") or [])[:14]:
                    txt = str(pt.get("text") if isinstance(pt, dict) else pt).strip()
                    if txt:
                        doc.paragraph(txt, bullet=True)
                if str(sub.get("visual") or "").strip():
                    doc.mcq_box("VISUAL: " + str(sub["visual"]).strip())
                if str(sub.get("arabic_box") or "").strip():
                    doc.arabic_box(str(sub["arabic_box"]).strip())
                for m in (sub.get("mcq_points") or [])[:4]:
                    if str(m).strip():
                        doc.mcq_box(str(m).strip())
                        mcq_all.append(str(m).strip())
        else:
            for pt in (sec.get("points") or [])[:16]:
                txt = str(pt.get("text") if isinstance(pt, dict) else pt).strip()
                if txt:
                    doc.paragraph(txt, bullet=True)
            for m in (sec.get("mcq_points") or [])[:4]:
                if str(m).strip():
                    doc.mcq_box(str(m).strip())
                    mcq_all.append(str(m).strip())
    notes = [str(x).strip() for x in (note.get("important_notes") or []) if str(x).strip()]
    if not notes:
        notes = mcq_all
    if notes:
        doc.section(len(sections) + 1, "Important Notes")
        for n in notes[:14]:
            doc.paragraph(n, bullet=True)
    doc.paragraph("Generated from the lecture recording. Review against the original lecture before the exam.",
                  size=8.6)
    return doc.close()


def build_note_pdf(note, meta, out_path):
    """مرحلتين: مرة عشان نعرف عدد الصفحات، ومرة عشان نكتب (صفحة ١ من ٣)."""
    setup_fonts()
    tmp = str(out_path) + ".count.pdf"
    try:
        pages = _render(note, meta, tmp, None)
        _render(note, meta, out_path, pages)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return out_path


# ============================================================
#  Gemini: رفع الملف + طلب المذكرة
# ============================================================

from google import genai
from google.genai import types as genai_types

SYSTEM_PROMPT = (
    "You are a study assistant for an Egyptian pharmacy student. You listen to a university "
    "lecture recording (Egyptian Arabic mixed with English medical terms) and produce a clean "
    "English lecture note ready for the exam. Explain concepts professionally and clearly so the student truly understands, reorganizing and clarifying what was said (not copying the lecturer's words). Never invent "
    "facts, drug names, numbers, or mechanisms that were not in the recording. If something is "
    "unclear in the audio, leave it out."
)

USER_PROMPT = """Transcribe this lecture recording and turn it into a structured English study note.

Return JSON only (nothing before or after it), exactly in this shape:

{
  "title": "Lecture title in English",
  "sections": [
    {
      "heading": "Section heading in English",
      "subsections": [
        {
          "heading": "Subheading in English",
          "points": [
            {"text": "One clear study point. Mark key terms like **dopamine** with double asterisks."}
          ],
          "mcq_points": ["The single most exam-testable fact of this subsection, as one complete sentence."],
          "visual": "A one-line flow diagram using arrows, e.g. Drug -> receptor blocked -> effect -> side effect",
          "arabic_box": "شرح وترجمة الجزء ده بالعربي بس"
        }
      ]
    }
  ],
  "important_notes": ["Short high-yield facts repeated at the end, one sentence each."]
}

Rules you must follow:
- Write everything in clear medical English, even if the lecturer spoke Arabic.
- 3 to 8 sections depending on lecture length; each section has 1 to 4 subsections.
- Each point is one or two short sentences, not a paragraph. Bold the key drug names, receptors, pathways and numbers with **double asterisks**.
- "mcq_points": only facts that could directly be an MCQ (mechanism, drug of choice, main side effect, pathway, definition). One per subsection, two at most. If none, use [].
- "important_notes": collect the highest-yield facts from the whole lecture (5 to 10), short and direct.
- Use ONLY what the lecturer actually said. Do not add outside knowledge, do not invent numbers, doses, drug names or classifications that were not mentioned.
- If the lecturer stressed or repeated something, make sure it appears in mcq_points and important_notes.

Make it highly professional: precise medical terminology, mechanism -> effect -> clinical relevance chains, comparisons between similar drugs/classes as separate points, doses/numbers exactly as stated, and a short 'Clinical Pearl' style point where the lecturer gave a practical tip. Never add facts not in the recording. Keep points in English ONLY, no Arabic words inside them. For each subsection add "arabic_box": a clear Arabic translation and explanation of that subsection's content, written in Arabic only. Mark every point the lecturer emphasized or said will come in the exam inside mcq_points.
"""

_client = None


def get_client():
    global _client
    if _client is None:
        _client = genai.Client(
            api_key=GEMINI_API_KEY,
            http_options=genai_types.HttpOptions(timeout=900_000),  # ١٥ دقيقة
        )
    return _client


class GeminiError(Exception):
    """خطأ في Gemini مع رسالة عربية جاهزة للمستخدم."""


def _explain(exc):
    """يحوّل استثناء Gemini لرسالة عربي مفهومة."""
    msg = str(exc)
    low = msg.lower()
    if "429" in msg or "resource_exhausted" in low or "quota" in low:
        return GeminiError(
            "الحد المجاني بتاع Gemini خلص دلوقتي (٤٢٩).\n"
            "استنى شوية وجرّب تاني، أو جرّب محاضرة أقصر، "
            "أو غيّر الموديل من سطر GEMINI_MODEL."
        )
    if "api key" in low or "api_key" in low or "401" in msg or "permission" in low:
        return GeminiError("مفتاح Gemini مش شغال. راجع GEMINI_API_KEY.")
    if "invalid" in low and "model" in low:
        return GeminiError(
            f"اسم الموديل «{GEMINI_MODEL}» مش موجود أو مش متاح لحسابك. "
            "غيّر GEMINI_MODEL لموديل تاني."
        )
    if "timeout" in low or "deadline" in low:
        return GeminiError("الطلب خد وقت أطول من المسموح. جرّب تاني أو قسّم التسجيل جزئين.")
    return GeminiError(f"مشكلة في Gemini: {msg[:300]}")


def upload_audio(path, mime, display_name):
    """يرفع الملف على Files API ويستنى لحد ما يبقى ACTIVE."""
    client = get_client()
    f = client.files.upload(
        file=str(path),
        config={"mime_type": mime, "display_name": (display_name or "lecture")[:60]},
    )
    for _ in range(90):
        state = getattr(f.state, "name", f.state)
        if str(state).upper().endswith("ACTIVE"):
            return f
        if str(state).upper().endswith("FAILED"):
            raise GeminiError("Gemini رفض الملف (FAILED). جرّب صيغة تانية زي mp3.")
        time.sleep(2)
        f = client.files.get(name=f.name)
    raise GeminiError("الملف اتأخر في الرفع. جرّب تاني.")


def _create_interaction(client, models=None, **kwargs):
    """يجرب الموديل السريع الأول، ولو زحمة (503) يبدل لموديل تاني على طول."""
    last = None
    for model in dict.fromkeys(models or FALLBACK_MODELS):
        try:
            return client.interactions.create(model=model, **kwargs)
        except Exception as exc:  # noqa: BLE001
            last = exc
            if "503" not in str(exc) and "high demand" not in str(exc) and "UNAVAILABLE" not in str(exc):
                raise
            print(f"[gemini] {model} زحمة، بنبدل لموديل تاني")
    raise last


GROQ_API_KEY = cfg("GROQ_API_KEY")

_groq_cache = {}
def _groq_transcribe(path):
    if path in _groq_cache:
        return _groq_cache[path]
    import requests
    with open(path, "rb") as fh:
        r = requests.post("https://api.groq.com/openai/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
            files={"file": (os.path.basename(path), fh, "audio/mpeg")},
            data={"model": "whisper-large-v3-turbo", "response_format": "text"},
            timeout=300)
    r.raise_for_status()
    _groq_cache[path] = r.text.strip()
    return _groq_cache[path]

def _groq_chat(system, user, max_tokens=12000):
    import requests
    r = requests.post("https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
        json={"model": "openai/gpt-oss-120b", "max_tokens": max_tokens,
              "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
        timeout=300)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


def request_note(file_obj, chunk_path=None):
    """يطلب المذكرة من Gemini ويرجّع (dict, النص الخام)."""
    if GROQ_API_KEY and chunk_path:
        try:
            text = _groq_transcribe(chunk_path)
            raw = _groq_chat(SYSTEM_PROMPT, USER_PROMPT + "\n\nLecture transcript:\n" + text, 14000)
            return parse_note_json(raw), raw
        except Exception as exc:
            print("[groq] note failed, fallback Gemini", exc)
    client = get_client()
    try:
        interaction = _create_interaction(
            client,
            system_instruction=SYSTEM_PROMPT,
            input=[
                {"type": "audio", "uri": file_obj.uri, "mime_type": file_obj.mime_type},
                {"type": "text", "text": USER_PROMPT},
            ],
            generation_config={"max_output_tokens": 14000},
        )
    except Exception as exc:  # noqa: BLE001
        raise _explain(exc)
    raw = interaction.output_text or ""
    if not raw.strip():
        raise GeminiError("Gemini رجّع رد فاضي. جرّب تاني.")
    return parse_note_json(raw), raw


TRANSCRIPT_PROMPT = """فرّغ التسجيل ده حرفياً بالظبط زي ما الدكتور قاله كلمة كلمة.
- من غير توقيتات خالص.
- الكلام العربي بالعربي زي ما اتقال، وأي كلمة إنجليزي اكتبها بالإنجليزي زي ما هي.
- متلخصش ومتعيدش صياغة ومتضيفش ومتحذفش أي حاجة.
- قسّم الكلام فقرات قصيرة حسب الأفكار.
- لو كلمة مش واضحة اكتب [مش واضح].
- ارجع النص بس.
"""


def request_transcript(file_obj, offset_min=0, chunk_path=None):
    """تفريغ حرفي سريع، بيشتغل بالتوازي مع المذكرة الطبية."""
    if GROQ_API_KEY and chunk_path:
        try:
            return _groq_transcribe(chunk_path)
        except Exception as exc:
            print("[groq] transcript failed, fallback Gemini", exc)
    client = get_client()
    try:
        interaction = _create_interaction(
            client, models=["gemini-3.6-flash", "gemini-3.8-flash", GEMINI_MODEL],
            input=[
                {"type": "audio", "uri": file_obj.uri, "mime_type": file_obj.mime_type},
                {"type": "text", "text": TRANSCRIPT_PROMPT},
            ],
            generation_config={"max_output_tokens": 16000},
        )
    except Exception as exc:  # noqa: BLE001
        raise _explain(exc)
    return (interaction.output_text or "").strip()


QUESTIONS_PROMPT = """اسمع المحاضرة وطلّع كل الأسئلة المهمة اللي الدكتور أكد عليها أو قال إنها مهمة أو جاية في الامتحان.
- اكتب كل سؤال وإجابته بالإنجليزي بس في جزء لوحده، وبعده سطر فيه --- وبعده الشرح بالعربي بس في جزء لوحده. متخلطش العربي وسط الإنجليزي.
- رتّب الأسئلة حسب ترتيب المحاضرة، ورقّمها.
- متخترعش أسئلة من بره المحاضرة؛ بس اللي الدكتور أكد عليه أو كرره أو قال مهم/امتحان.
- ارجع النص بس.
"""

def request_questions(file_obj, chunk_path=None):
    if GROQ_API_KEY and chunk_path:
        try:
            text = _groq_transcribe(chunk_path)
            return _groq_chat("You extract exam questions from lecture transcripts.", QUESTIONS_PROMPT + "\n\nLecture transcript:\n" + text, 9000).strip()
        except Exception as exc:
            print("[groq] questions failed, fallback Gemini", exc)
    client = get_client()
    try:
        interaction = _create_interaction(client, models=["gemini-3.6-flash", "gemini-3.8-flash", GEMINI_MODEL], input=[
            {"type": "audio", "uri": file_obj.uri, "mime_type": file_obj.mime_type},
            {"type": "text", "text": QUESTIONS_PROMPT}], generation_config={"max_output_tokens": 9000})
    except Exception as exc:
        raise _explain(exc)
    return (interaction.output_text or "").strip()


def build_transcript_pdf(text, title, out_path):
    setup_fonts()
    doc = NotePDF(out_path, title or "التفريغ الحرفي", "تفريغ حرفي من تسجيل المحاضرة")
    for para in re.split(r"\n\s*\n", text or ""):
        para = para.strip()
        if para:
            doc.bullet(para.replace("\n", " "))
    doc.close()
    return out_path


def delete_file(file_obj):
    try:
        get_client().files.delete(name=file_obj.name)
    except Exception:  # noqa: BLE001
        pass


def parse_note_json(raw):
    """يستخرج JSON من رد الموديل (بيتسامح مع ```json وزيادة كلام)."""
    txt = raw.strip()
    txt = re.sub(r"^```(?:json)?", "", txt).strip()
    txt = re.sub(r"```$", "", txt).strip()
    start, end = txt.find("{"), txt.rfind("}")
    if start != -1 and end > start:
        try:
            data = json.loads(txt[start:end + 1])
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    return fallback_note(raw)


def fallback_note(raw):
    """لو الموديل مارجّعش JSON سليم: بنرسم النص زي ما هو بدل ما نضيّع الشغل."""
    lines = [l.strip(" -•\t") for l in raw.splitlines()]
    points = [l for l in lines if len(l) > 25][:40]
    return {
        "title": "Lecture Note",
        "summary": [],
        "sections": [{"heading": "Lecture Notes", "points": points}],
        "stressed": [],
        "exam_takeaways": [],
    }


# ============================================================
#  تليجرام
# ============================================================

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputProfilePhotoStatic
from telegram.ext import CallbackQueryHandler, Application, CommandHandler, MessageHandler, ContextTypes, filters

# الصيغ اللي Gemini بيقبلها (من دوكيومنتيشن Audio understanding)
SUPPORTED = {
    ".mp3": "audio/mp3", ".m4a": "audio/m4a", ".mp4": "audio/mp4",
    ".wav": "audio/wav", ".ogg": "audio/ogg", ".oga": "audio/ogg",
    ".opus": "audio/opus", ".aac": "audio/aac", ".flac": "audio/flac",
    ".aiff": "audio/aiff", ".aif": "audio/aiff", ".webm": "audio/webm",
}

WELCOME = (
    "أهلاً 👋\n\n"
    "ابعتلي تسجيل المحاضرة وأنا أرجّعلك مذكرة PDF إنجليزية مرتّبة: "
    "أقسام مرقمة، بوكسات MCQ POINT، وImportant Notes في الآخر.\n\n"
    "• الصيغ: mp3 / m4a / wav / ogg / oga / opus / aac / flac / aiff / webm\n"
    "• أقصى حجم: ٢٠ ميجا (ده حد تليجرام نفسه للبوتات)\n"
    "• التسجيل الأكبر من ٢٠ ميجا: ارفعه على جوجل درايف وابعتي اللينك (خلي المشاركة «أي حد معاه اللينك»)\n\n"
    "ابعت الملف وأنا أبدأ على طول."
)

BUSY_USERS = set()
JOB_LOCK = asyncio.Semaphore(1)   # محاضرة واحدة في نفس الوقت (أرفق للحد المجاني)


# تليجرام بيبعت أنواع زي audio/mpeg، وGemini بيسميها audio/mp3
MIME_ALIASES = {
    "audio/mpeg": "audio/mp3", "audio/x-mp3": "audio/mp3", "audio/mp3": "audio/mp3",
    "audio/x-m4a": "audio/m4a", "audio/m4a": "audio/m4a", "audio/mp4": "audio/m4a",
    "audio/x-wav": "audio/wav", "audio/wave": "audio/wav",
    "audio/vorbis": "audio/ogg", "audio/x-ogg": "audio/ogg",
    "audio/x-flac": "audio/flac", "audio/x-aiff": "audio/aiff",
}


def _pick_mime(filename, declared):
    ext = Path(filename or "").suffix.lower()
    if ext in SUPPORTED:
        return SUPPORTED[ext]
    declared = (declared or "").lower().split(";")[0].strip()
    if declared in SUPPORTED.values():
        return declared
    return MIME_ALIASES.get(declared)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(WELCOME)


async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"chat id: {update.effective_chat.id}")


PENDING_CHOICES = {}

async def _ask_choices(msg, user_id, remaining=None):
    remaining = remaining or {"medical", "transcript", "questions"}
    fut = asyncio.get_running_loop().create_future()
    PENDING_CHOICES[user_id] = fut
    labels = {"medical": "🩺 تفريغ طبي", "transcript": "📝 تفريغ حرفي", "questions": "❓ الأسئلة المهمة"}
    row = [InlineKeyboardButton(labels[m], callback_data=f"mode:{m}") for m in ("medical", "transcript", "questions") if m in remaining]
    rows = [row[i:i+2] for i in range(0, len(row), 2)]
    if len(remaining) > 1:
        rows.append([InlineKeyboardButton("🔥 الكل", callback_data="mode:all")])
    rows.append([InlineKeyboardButton("✅ خلصت كده", callback_data="mode:done")])
    await msg.reply_text("عايز أطلعلك إيه؟ اختار واحد، وبعد ما يخلص تقدر تختار اللي بعده.", reply_markup=InlineKeyboardMarkup(rows))
    try:
        return await asyncio.wait_for(fut, timeout=900)
    except asyncio.TimeoutError:
        return set()
    finally:
        PENDING_CHOICES.pop(user_id, None)

async def _choose_and_process(msg, status, audio_path, mime, name, duration, workdir, user_id):
    remaining = {"medical", "transcript", "questions"}
    while remaining:
        modes = await _ask_choices(msg, user_id, remaining)
        if not modes:
            break
        modes &= remaining
        await _process_audio(msg, status, audio_path, mime, name, duration, workdir, modes)
        remaining -= modes
        if remaining:
            await msg.reply_text("تمام، اللي فاضل تقدر تختاره دلوقتي 👇")

async def handle_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    mode = (q.data or "").split(":", 1)[-1]
    modes = {"medical", "transcript", "questions"} if mode == "all" else (set() if mode == "done" else {mode})
    fut = PENDING_CHOICES.get(update.effective_user.id)
    if fut and not fut.done():
        fut.set_result(modes)
        await q.message.reply_text("تمام، بشتغل على اختيارك ⏳")
    else:
        await q.message.reply_text("الاختيار ده انتهى، ابعت الريك تاني.")


async def _progress(status, stop, est_sec=180):
    pct = 1
    interval = max(1.5, est_sec / 100)
    while not stop.is_set():
        bar = "█" * (pct // 10) + "░" * (10 - pct // 10)
        try:
            await status.edit_text(f"⏳ بيحضّر ملفاتك... {pct}%\n{bar}")
        except Exception:
            pass
        pct = min(99, pct + 1)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass


def _split_audio(audio_path, workdir, chunk_sec=480):
    import subprocess
    try:
        out = subprocess.run(["ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0",audio_path], capture_output=True, text=True, timeout=60)
        dur = float(out.stdout.strip() or 0)
    except Exception:
        dur = 0
    if dur <= chunk_sec + 60:
        return [(audio_path, 0)]
    chunks, start, i = [], 0, 0
    while start < dur:
        cp = os.path.join(workdir, f"chunk{i}.mp3")
        r = subprocess.run(["ffmpeg","-y","-v","error","-ss",str(start),"-t",str(chunk_sec),"-i",audio_path,"-vn","-ac","1","-ar","16000","-b:a","64k",cp], capture_output=True, timeout=600)
        if r.returncode == 0 and os.path.exists(cp) and os.path.getsize(cp) > 1000:
            chunks.append((cp, start // 60))
        start += chunk_sec; i += 1
    return chunks or [(audio_path, 0)]


async def _process_audio(msg, status, audio_path, mime, name, duration, workdir, modes=None):
    modes = modes or {"medical", "transcript"}
    if os.path.getsize(audio_path) > MAX_UPLOAD_MB * 1024 * 1024:
        await status.edit_text("الملف كبير أوي على Gemini. قسّمه جزئين.")
        return
    stop = asyncio.Event()
    est = max(60, int((duration or 1800) / 8) * max(1, len(modes)))
    prog_task = asyncio.create_task(_progress(status, stop, est))
    try:
        return await _process_inner(msg, status, audio_path, mime, name, duration, workdir, modes)
    finally:
        stop.set()
        prog_task.cancel()

async def _process_inner(msg, status, audio_path, mime, name, duration, workdir, modes):
    async with JOB_LOCK:
        chunks = await asyncio.to_thread(_split_audio, audio_path, workdir)
        print(f"[bot] المحاضرة اتقسمت {len(chunks)} جزء")
        note = {"title": "Lecture", "sections": [], "important_notes": []}
        transcript_parts, question_parts = [], []
        sem = asyncio.Semaphore(4)
        async def _one_chunk(cp, offset):
            async with sem:
                file_obj = await asyncio.to_thread(upload_audio, cp, "audio/mpeg" if cp.endswith(".mp3") else mime, name or "lecture")
                try:
                    jobs = {}
                    if "medical" in modes: jobs["note"] = asyncio.to_thread(request_note, file_obj, cp)
                    if "transcript" in modes: jobs["transcript"] = asyncio.to_thread(request_transcript, file_obj, offset, cp)
                    if "questions" in modes: jobs["questions"] = asyncio.to_thread(request_questions, file_obj, cp)
                    try:
                        res = await asyncio.wait_for(asyncio.gather(*jobs.values()), timeout=420)
                    except asyncio.TimeoutError:
                        raise RuntimeError("Gemini طول قوي في جزء من المحاضرة، ابعت تاني وهيشتغل")
                    print(f"[bot] جزء خلص ({cp})", flush=True)
                    return dict(zip(jobs.keys(), res))
                finally:
                    
                    if file_obj: await asyncio.to_thread(delete_file, file_obj)
        all_results = await asyncio.gather(*[_one_chunk(cp, off) for cp, off in chunks])
        for results in all_results:
            if "note" in results:
                n, _raw = results["note"]
                if note["title"] == "Lecture" and n.get("title"): note["title"] = n["title"]
                note["sections"].extend(n.get("sections") or [])
                note["important_notes"].extend(n.get("important_notes") or [])
            if results.get("transcript"): transcript_parts.append(results["transcript"])
            if results.get("questions"): question_parts.append(results["questions"])
        transcript = "\n\n".join(transcript_parts)
        questions = "\n\n".join(question_parts)
        safe = re.sub(r"[^\w\u0600-\u06FF-]+", "_", (note.get("title") or "lecture"))[:40].strip("_")
        pdf_path = os.path.join(workdir, f"{safe or 'lecture'}.pdf")
        meta = {"filename": name, "duration": duration}
        await asyncio.to_thread(build_note_pdf, note, meta, pdf_path)
    transcript_path = os.path.join(workdir, f"{safe or 'lecture'}-transcript.pdf")
    if transcript:
        await asyncio.to_thread(build_transcript_pdf, transcript,
                                note.get("title") or "التفريغ الحرفي", transcript_path)
    if "medical" in modes:
        with open(pdf_path, "rb") as fh:
            await msg.reply_document(document=fh, filename=os.path.basename(pdf_path),
                caption="✅ التلخيص الطبي جاهز. بوكسات MCQ POINT هي أهم نقاط الامتحان.")
    if questions:
        qpath = os.path.join(workdir, f"{safe or 'lecture'}-questions.pdf")
        await asyncio.to_thread(build_transcript_pdf, questions, "الأسئلة المهمة", qpath)
        with open(qpath, "rb") as fh:
            await msg.reply_document(document=fh, filename=os.path.basename(qpath),
                caption="✅ الأسئلة المهمة اللي الدكتور أكد عليها.")
    if transcript and os.path.exists(transcript_path):
        with open(transcript_path, "rb") as fh:
            await msg.reply_document(
                document=fh,
                filename=os.path.basename(transcript_path),
                caption="✅ التفريغ الحرفي للمحاضرة.",
            )
    await status.edit_text("✅ خلصت 100%. الملفات فوق 👆")


async def handle_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    media = msg.audio or msg.voice or msg.document
    if media is None:
        return

    user_id = update.effective_user.id
    name = getattr(media, "file_name", "") or ""
    declared = getattr(media, "mime_type", "") or ""
    size = media.file_size or 0
    duration = getattr(media, "duration", 0) or 0

    # ---- فلتر الحجم: حد تليجرام نفسه ----
    if size > MAX_TELEGRAM_MB * 1024 * 1024:
        await msg.reply_text(
            f"الملف حجمه {size / 1048576:.1f} ميجا، وتليجرام مش بيسمح للبوت ينزّل أكتر من "
            f"{MAX_TELEGRAM_MB} ميجا.\n\n"
            "الحل: ارفع الملف على جوجل درايف وابعتي اللينك (المشاركة: أي حد معاه اللينك)، "
            "أو قلّل جودة التسجيل (mp3 64kbps كفاية للتفريغ)."
        )
        return

    # ---- فلتر الصيغة ----
    mime = _pick_mime(name, declared)
    if mime is None:
        if msg.document and not declared.startswith("audio/"):
            await msg.reply_text(
                "الملف ده مش صوت. ابعته mp3 أو m4a أو wav أو ogg، "
                "أو ابعته كـ voice note من تليجرام."
            )
        else:
            await msg.reply_text(
                f"الصيغة «{Path(name).suffix or 'مش معروفة'}» مش مدعومة.\n"
                "الصيغ الشغالة: mp3 / m4a / wav / ogg / oga / opus / aac / flac / aiff / webm."
            )
        return

    if user_id in BUSY_USERS:
        await msg.reply_text("عندك محاضرة بتتعالج دلوقتي. استنى تخلص وأنا أبدأ في اللي بعدها.")
        return

    BUSY_USERS.add(user_id)
    workdir = tempfile.mkdtemp(prefix="lecture_")
    status = None
    try:
        status = await msg.reply_text("⏳ وصلني الملف. بننزّله...")

        tg_file = await context.bot.get_file(media.file_id)
        ext = (Path(name).suffix.lower()
               or Path(getattr(tg_file, "file_path", "") or "").suffix.lower()
               or ".mp3")
        audio_path = os.path.join(workdir, "lecture" + ext)
        local_path = getattr(tg_file, "file_path", "") or ""
        if BOT_API_ROOT and os.path.isabs(local_path) and os.path.exists(local_path):
            # السيرفر المحلي (--local) بيرجع مسار الملف على نفس الجهاز
            shutil.copyfile(local_path, audio_path)
        else:
            await tg_file.download_to_drive(custom_path=audio_path)

        await _choose_and_process(msg, status, audio_path, mime, name, duration, workdir, user_id)

    except GeminiError as exc:
        if status:
            await status.edit_text(f"⚠️ {exc}")
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        if status:
            await status.edit_text(f"⚠️ حصلت مشكلة مش متوقعة: {str(exc)[:250]}")
    finally:
        BUSY_USERS.discard(user_id)
        for p in Path(workdir).glob("*"):
            try:
                p.unlink()
            except OSError:
                pass
        try:
            os.rmdir(workdir)
        except OSError:
            pass


# ---- لينكات جوجل درايف (للمحاضرات الأكبر من حد تليجرام) ----
DRIVE_ID_RE = re.compile(
    r"(?:drive\.google\.com/(?:file/d/|open\?id=|uc\?(?:[^#]*&)?id=)|docs\.google\.com/[^/]+/d/)([A-Za-z0-9_-]{10,})")
MAX_DRIVE_MB = 500


def _download_drive(file_id, workdir):
    """ينزّل ملف درايف عام (أي حد معاه اللينك). يرجّع (path, filename)."""
    import http.cookiejar
    import urllib.parse
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("User-Agent", "Mozilla/5.0")]
    url = ("https://drive.usercontent.google.com/download?id=" + file_id
           + "&export=download&confirm=t")
    resp = opener.open(url, timeout=120)
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if "text/html" in ctype:
        raise ValueError("اللينك مش عام أو الملف مش متاح للتنزيل. "
                         "خلي المشاركة في درايف «أي حد معاه اللينك» وحاول تاني.")
    disp = resp.headers.get("Content-Disposition") or ""
    m = re.search(r"filename\*=UTF-8''([^;]+)", disp) or re.search(r'filename="([^"]+)"', disp)
    filename = urllib.parse.unquote(m.group(1)) if m else "lecture.mp3"
    ext = Path(filename).suffix.lower() or ".mp3"
    path = os.path.join(workdir, "lecture" + ext)
    total = 0
    with open(path, "wb") as fh:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_DRIVE_MB * 1024 * 1024:
                raise ValueError(f"الملف أكبر من {MAX_DRIVE_MB} ميجا، قسّمه جزئين.")
            fh.write(chunk)
    return path, filename, ctype


async def handle_drive_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    m = DRIVE_ID_RE.search(msg.text or "")
    if not m:
        await msg.reply_text(
            "ابعتلي تسجيل المحاضرة صوت، أو لينك جوجل درايف للملف "
            "(المشاركة: أي حد معاه اللينك) لو أكبر من ٢٠ ميجا.")
        return
    user_id = update.effective_user.id
    if user_id in BUSY_USERS:
        await msg.reply_text("عندك محاضرة بتتعالج دلوقتي. استنى تخلص وأنا أبدأ في اللي بعدها.")
        return
    BUSY_USERS.add(user_id)
    workdir = tempfile.mkdtemp(prefix="lecture_")
    status = None
    try:
        status = await msg.reply_text("⏳ بننزّل المحاضرة من جوجل درايف...")
        audio_path, name, ctype = await asyncio.to_thread(
            _download_drive, m.group(1), workdir)
        mime = _pick_mime(name, ctype)
        if mime is None:
            await status.edit_text(
                "الملف اللي في اللينك مش صوت مدعوم. الصيغ: mp3 / m4a / wav / ogg / opus / aac / flac.")
            return
        await _choose_and_process(msg, status, audio_path, mime, name, 0, workdir, user_id)
    except (ValueError, GeminiError) as exc:
        if status:
            await status.edit_text(f"⚠️ {exc}")
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        if status:
            await status.edit_text(f"⚠️ حصلت مشكلة في التنزيل من درايف: {str(exc)[:200]}")
    finally:
        BUSY_USERS.discard(user_id)
        for fp in Path(workdir).glob("*"):
            try:
                fp.unlink()
            except OSError:
                pass
        try:
            os.rmdir(workdir)
        except OSError:
            pass


async def handle_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ده فيديو، وأنا بشتغل على الصوت. حوّله mp3 أو m4a وابعته، "
        "أو سجّل المحاضرة صوت بس المرة الجاية (أخف وأسرع في الرفع)."
    )


def build_app():
    builder = Application.builder().token(BOT_TOKEN).concurrent_updates(True)
    if BOT_API_ROOT:
        builder = (builder.base_url(f"{BOT_API_ROOT}/bot")
                          .base_file_url(f"{BOT_API_ROOT}/file/bot")
                          .local_mode(True))
    app = builder.build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CallbackQueryHandler(handle_choice, pattern=r"^mode:"))
    app.add_handler(CommandHandler("help", cmd_start))
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(MessageHandler(
        filters.AUDIO | filters.VOICE | filters.Document.ALL, handle_media))
    app.add_handler(MessageHandler(filters.VIDEO | filters.VIDEO_NOTE, handle_video))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_drive_link))
    return app


def start_health_server(port):
    """سيرفر HTTP صغير، محتاجه بس لو شغّال على استضافة زي Render (بتبص على بورت)."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    srv = HTTPServer(("0.0.0.0", int(port)), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"[health] بيسمع على بورت {port}")


async def _set_profile(app):
    try:
        await app.bot.set_my_name(name="تفريغ ريكوردات المخروبه")
        print("[bot] الاسم اتغير")
    except Exception as exc:
        print("[bot] تغيير الاسم فشل", exc)
    photo = BASE_DIR / "profile.jpg"
    if photo.exists():
        try:
            await app.bot.set_my_profile_photo(photo=InputProfilePhotoStatic(photo=photo.read_bytes()))
            print("[bot] الصورة اتغيرت")
        except Exception as exc:
            print("[bot] تغيير الصورة فشل", exc)


async def _run(app):
    await app.initialize()
    await app.start()
    await _set_profile(app)
    await app.updater.start_polling(drop_pending_updates=True)
    print(f"[bot] شغال على موديل {GEMINI_MODEL}")
    port = os.getenv("PORT")
    if port:
        start_health_server(port)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
    await stop.wait()
    await app.updater.stop()
    await app.stop()
    await app.shutdown()


# ============================================================
#  اختبار محلي من غير توكن: بيولّد PDF من بيانات وهمية
# ============================================================

SAMPLE_NOTE = {
    "title": "Pharmacology of Antipsychotic Agents",
    "sections": [
        {"heading": "Pathophysiology of Psychosis", "subsections": [
            {"heading": "Dopamine Theory", "points": [
                {"text": "**Psychosis** is a loss of reality, with **hallucinations** and **delusions** as core features."},
                {"text": "Increased **dopamine** in the **mesolimbic pathway** causes positive symptoms."},
                {"text": "Decreased **dopamine** in the **mesocortical pathway** causes negative symptoms."},
            ], "mcq_points": [
                "Positive symptoms of schizophrenia are due to increased **dopamine** activity in the **mesolimbic pathway**.",
            ]},
        ]},
        {"heading": "Antipsychotic Pharmacotherapy", "subsections": [
            {"heading": "Typical Antipsychotics", "points": [
                {"text": "Examples: **haloperidol** and **chlorpromazine**."},
                {"text": "They mainly block **D2 dopamine receptors** and treat positive symptoms."},
            ], "mcq_points": [
                "Typical antipsychotics act mainly by blocking **D2 receptors**.",
            ]},
        ]},
    ],
    "important_notes": [
        "Mesolimbic dopamine excess causes positive symptoms.",
        "Typical antipsychotics block **D2 receptors**.",
    ],
}


def selftest():
    setup_fonts()
    out = BASE_DIR / "selftest-note.pdf"
    build_note_pdf(SAMPLE_NOTE, {"filename": "lecture-01.m4a", "duration": 2760}, out)
    print(f"تم: {out}")
    return 0


def main():
    if "--selftest" in sys.argv:
        return selftest()
    missing = []
    if not BOT_TOKEN:
        missing.append("BOT_TOKEN")
    if not GEMINI_API_KEY:
        missing.append("GEMINI_API_KEY")
    if missing:
        print("ناقص: " + " و ".join(missing))
        print("حطهم في أول الملف، أو في config.env، أو كـ environment variables.")
        return 1
    try:
        setup_fonts()
    except Exception as exc:  # noqa: BLE001
        print("مشكلة في تجهيز الخط العربي:", exc)
        print("نزّل Amiri-Regular.ttf و Amiri-Bold.ttf من github.com/google/fonts "
              "(مجلد ofl/amiri) وحطهم في فولدر fonts جنب bot.py، وبعدها شغّله تاني.")
        return 1
    app = build_app()
    asyncio.run(_run(app))
    return 0


if __name__ == "__main__":
    sys.exit(main())
