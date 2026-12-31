#!/usr/bin/env python3
"""Render a Markdown persona draft into a 1080p 60fps vertical scrolling video (MP4).

Designed for Xiaohongshu / WeChat Channels / Douyin long-text reading videos:
- Default 1080x1920 (9:16), 60fps, silent (optional --bgm), 5.0s end hold
- Automatically strips YAML frontmatter, `## 发布配套`, and `## 改写自检`
- Auto-discovers sibling `<draft_stem>_头图.{png,jpg,jpeg,webp}` if `--header` is omitted
- Warm dark editorial palette (#2e2926) with smoothstep header fade & platform safe margins
- Pure local Python (Pillow + NumPy) + FFmpeg (macOS VideoToolbox HW accel / libx264 fallback)
- Zero browser dependency; works identically across any Agent or local terminal

Usage examples:
    python3 workflow/scripts/render_scroll_video.py path/to/draft.md
    python3 workflow/scripts/render_scroll_video.py path/to/draft.md --header cover.png --preview
    python3 workflow/scripts/render_scroll_video.py draft1.md draft2.md --hold-end 5 --fps 60
"""

from __future__ import annotations

import argparse
import glob
import math
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# Auto-switch to a local Python interpreter that has Pillow + NumPy when launched from minimal Agent runtimes
sys.path.insert(0, str(Path(__file__).resolve().parent))
from py_env import ensure_python_modules

ensure_python_modules(("PIL", "numpy"), "render_scroll_video.py")

import numpy as np
from PIL import Image, ImageDraw, ImageFont


# ---------------------------------------------------------------------------
# Constants & Typography Rules (aligned with md2scroll reference + 1080p60 upgrade)
# ---------------------------------------------------------------------------

NO_START = set("，。、；：！？）】》」』〉”’…—～·,.;:!?)]}%‰℃゜ー々")
NO_END = set("（【《「『〈“‘([{")

HEADER_EXTS = (".png", ".jpg", ".jpeg", ".webp")


@dataclass
class Config:
    width: int = 1080
    height: int = 1920
    fps: int = 60
    speed_base: float = 68.0         # px/s at 720x1280 reference (102 px/s at 1080p)
    hold_start: float = 0.5
    hold_end: float = 5.0
    font_size_base: int = 35
    title_size_base: int = 0         # 0 = auto dynamic H1 sizing (thumb-stopping Songti Black)
    subtitle_size_base: int = 28
    para_gap_base: int = 56
    line_height: float = 1.44
    title_line_height: float = 1.34
    margin_left_base: int = 44       # leaves right safe area for XHS/Channels action icons
    text_width_base: int = 548
    text_top_base: int = 548
    end_y_base: int = 1065
    justify: bool = True
    header_height_base: int = 900
    fade_start: float = 0.45
    image_anchor: float = 0.30
    clip_top_base: int = 100
    top_fade_base: int = 42
    fade_top_base: int = 1090
    fade_bottom_base: int = 1190
    bg: str = "#2e2926"
    text_color: str = "#f2ede7"
    bold_text_color: str = "#ffffff"
    title_color: str = "#ffffff"
    title_sub_color: str = "#f7dfb6"
    h2_color: str = "#f3dfc6"
    subtitle_color: str = "#c9c5c2"
    quote_color: str = "#bdb8b4"
    title_highlight_rgba: tuple[int, int, int, int] = (224, 152, 62, 138)
    title_accent_rgba: tuple[int, int, int, int] = (232, 162, 68, 245)
    font_style: str = "hybrid"       # "hybrid" (Songti Black H1 + PingFang Medium/Semibold body) | "serif" | "sans"
    theme: str = "default"
    h1_bar_style: str = "highlight"  # "highlight" (marker block) | "underline" | "none"
    h2_marker: str = ""              # "" | "dot" | "bar"
    brand_label: str = ""
    brand_style: str = "none"        # "none" | "pill" | "rule"
    subpixel: bool = True            # True = silky sub-pixel vertical interpolation (eliminates 1/2px judder)
    vertical_aa: float = 0.08        # gentle 3-tap vertical anti-flicker kernel weight on body text (0 to disable)
    bitrate_mbps: float = 12.0       # high bitrate eliminates H.264 compression flicker; libx264 uses CRF 16
    encoder: str = "auto"            # "auto" | "videotoolbox" | "libx264"

    @property
    def kx(self) -> float:
        return self.width / 720.0

    @property
    def ky(self) -> float:
        return self.height / 1280.0

    def sx(self, v: float) -> int:
        return int(round(v * self.kx))

    def sy(self, v: float) -> int:
        return int(round(v * self.ky))

    @property
    def speed(self) -> float:
        return self.speed_base * self.ky

    @property
    def font_size(self) -> int:
        return self.sx(self.font_size_base)

    @property
    def title_size(self) -> int:
        return self.sx(self.title_size_base)

    @property
    def subtitle_size(self) -> int:
        return self.sx(self.subtitle_size_base)

    @property
    def para_gap(self) -> int:
        return self.sx(self.para_gap_base)

    @property
    def margin_left(self) -> int:
        return self.sx(self.margin_left_base)

    @property
    def text_width(self) -> int:
        return self.sx(self.text_width_base)

    @property
    def text_top(self) -> int:
        return self.sy(self.text_top_base)

    @property
    def end_y(self) -> int:
        return self.sy(self.end_y_base)

    @property
    def header_height(self) -> int:
        return self.sy(self.header_height_base)

    @property
    def clip_top(self) -> int:
        return self.sy(self.clip_top_base)

    @property
    def top_fade(self) -> int:
        return self.sy(self.top_fade_base)

    @property
    def fade_top(self) -> int:
        return self.sy(self.fade_top_base)

    @property
    def fade_bottom(self) -> int:
        return self.sy(self.fade_bottom_base)


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


VIDEO_THEMES = ("default", "taotao", "lilaoshi")


def apply_video_theme(c: Config, theme: str) -> None:
    """Apply persona-specific visual identity so two personas never look like one account."""
    c.theme = theme
    if theme == "taotao":
        # 桃桃妈：暖棕夜色 + 杏橘色标记高亮 + 全宋体温润感 + 圆点手记署名
        c.bg = "#2A201B"
        c.text_color = "#F2E6DA"
        c.bold_text_color = "#FFF9F1"
        c.title_color = "#FFFFFF"
        c.title_sub_color = "#F4D4AE"
        c.h2_color = "#F3C79A"
        c.subtitle_color = "#D5C2B4"
        c.quote_color = "#D6C2B4"
        c.title_highlight_rgba = (214, 116, 69, 142)
        c.title_accent_rgba = (224, 134, 82, 245)
        c.font_style = "serif"
        c.h1_bar_style = "highlight"
        c.h2_marker = "dot"
        c.brand_label = ""
        c.brand_style = "none"
        c.line_height = 1.50
        c.para_gap_base = 62
    elif theme == "lilaoshi":
        # 李老师：深墨青底色 + 灰绿细线 + 全黑体清晰实操感 + 直角栏目署名
        c.bg = "#152426"
        c.text_color = "#E7EFEB"
        c.bold_text_color = "#FFFFFF"
        c.title_color = "#F7FBF9"
        c.title_sub_color = "#BFDACF"
        c.h2_color = "#A8D2C2"
        c.subtitle_color = "#AFC5BD"
        c.quote_color = "#A9BCB5"
        c.title_highlight_rgba = (47, 93, 80, 0)
        c.title_accent_rgba = (143, 181, 160, 235)
        c.font_style = "sans"
        c.h1_bar_style = "underline"
        c.h2_marker = "bar"
        c.brand_label = ""
        c.brand_style = "none"
        c.line_height = 1.46
        c.para_gap_base = 58


# ---------------------------------------------------------------------------
# Font Discovery (macOS / Linux / Windows)
# ---------------------------------------------------------------------------

def _find_ttc_index(font_path: str, preferred_names: list[tuple[str, str]]) -> int | None:
    for i in range(24):
        try:
            f = ImageFont.truetype(font_path, 32, index=i)
            name = f.getname()
        except Exception:
            break
        for fam, style in preferred_names:
            if fam.lower() in name[0].lower() and style.lower() in name[1].lower():
                return i
    return None


def _resolve_serif_pair() -> tuple[tuple[str, int], tuple[str, int]] | None:
    for sp in ("/System/Library/Fonts/Supplemental/Songti.ttc", "/System/Library/Fonts/Songti.ttc"):
        if os.path.exists(sp):
            body_idx = _find_ttc_index(sp, [("Songti SC", "Bold"), ("Songti SC", "Regular")])
            heavy_idx = _find_ttc_index(sp, [("Songti SC", "Black"), ("Songti SC", "Bold")])
            if body_idx is not None:
                return (sp, body_idx), (sp, heavy_idx if heavy_idx is not None else body_idx)

    for reg_p, bold_p in (
        ("/usr/share/fonts/opentype/noto/NotoSerifCJK-SemiBold.ttc", "/usr/share/fonts/opentype/noto/NotoSerifCJK-Black.ttc"),
        ("/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc", "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc"),
        ("/usr/share/fonts/noto-cjk/NotoSerifCJK-Bold.ttc", "/usr/share/fonts/noto-cjk/NotoSerifCJK-Black.ttc"),
    ):
        if os.path.exists(reg_p):
            return (reg_p, 0), (bold_p if os.path.exists(bold_p) else reg_p, 0)

    for wp in ("C:/Windows/Fonts/simsun.ttc", "C:/Windows/Fonts/STSONG.TTF"):
        if os.path.exists(wp):
            return (wp, 0), (wp, 0)
    return None


def _resolve_sans_pair() -> tuple[tuple[str, int], tuple[str, int]] | None:
    pingfang_candidates = (
        glob.glob("/System/Library/AssetsV2/com_apple_MobileAsset_Font*/*/AssetData/PingFang.ttc")
        + ["/System/Library/Fonts/PingFang.ttc"]
    )
    for pf in pingfang_candidates:
        if os.path.exists(pf):
            reg_idx = _find_ttc_index(pf, [("PingFang SC", "Medium"), ("PingFang SC", "Regular")])
            bold_idx = _find_ttc_index(pf, [("PingFang SC", "Semibold"), ("PingFang SC", "Medium")])
            if reg_idx is not None:
                return (pf, reg_idx), (pf, bold_idx if bold_idx is not None else reg_idx)

    hiragino = "/System/Library/Fonts/Hiragino Sans GB.ttc"
    if os.path.exists(hiragino):
        reg_idx = _find_ttc_index(hiragino, [("Hiragino Sans GB", "W3")]) or 0
        bold_idx = _find_ttc_index(hiragino, [("Hiragino Sans GB", "W6")]) or reg_idx
        return (hiragino, reg_idx), (hiragino, bold_idx)

    heiti_med = "/System/Library/Fonts/STHeiti Medium.ttc"
    if os.path.exists(heiti_med):
        idx = _find_ttc_index(heiti_med, [("Heiti SC", "Medium")]) or 0
        return (heiti_med, idx), (heiti_med, idx)

    for reg_p, bold_p in (
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Medium.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
        ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc"),
        ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
    ):
        if os.path.exists(reg_p):
            return (reg_p, 0), (bold_p if os.path.exists(bold_p) else reg_p, 0)

    win_reg = "C:/Windows/Fonts/msyh.ttc"
    win_bold = "C:/Windows/Fonts/msyhbd.ttc"
    if os.path.exists(win_reg):
        return (win_reg, 0), (win_bold if os.path.exists(win_bold) else win_reg, 0)
    return None


def resolve_font_specs(
    custom_regular: str | None = None,
    custom_bold: str | None = None,
    font_style: str = "hybrid",
) -> tuple[tuple[str, int], tuple[str, int], tuple[str, int]]:
    """Return (body_spec, bold_spec, h1_spec).

    - `hybrid` (default, anti-flicker gold standard):
      H1 uses Songti SC Black (thumb-stopping, matches render_cards.py),
      body uses PingFang SC Medium & bold/H2 uses PingFang SC Semibold (uniform strokes, zero flicker).
    - `serif`: all Songti SC Bold/Black.
    - `sans`: all PingFang SC Medium/Semibold.
    """
    if custom_regular:
        reg = (custom_regular, 0)
        bold = (custom_bold or custom_regular, 0)
        return reg, bold, bold

    serif = _resolve_serif_pair()
    sans = _resolve_sans_pair()

    if font_style == "hybrid":
        if sans and serif:
            return sans[0], sans[1], serif[1]
        if sans:
            return sans[0], sans[1], sans[1]
        if serif:
            return serif[0], serif[1], serif[1]
    elif font_style == "serif":
        if serif:
            return serif[0], serif[1], serif[1]
        if sans:
            return sans[0], sans[1], sans[1]
    else:
        if sans:
            return sans[0], sans[1], sans[1]
        if serif:
            return serif[0], serif[1], serif[1]

    raise FileNotFoundError(
        "未找到可用的中文字体，请通过 --font 指定 .ttf/.otf/.ttc 字体文件路径。"
    )


class FontManager:
    def __init__(
        self,
        reg_spec: tuple[str, int],
        bold_spec: tuple[str, int],
        h1_spec: tuple[str, int] | None = None,
    ) -> None:
        self.specs = {
            "regular": reg_spec,
            "bold": bold_spec,
            "h1": h1_spec or bold_spec,
        }
        self._fonts: dict[tuple[int, str], ImageFont.FreeTypeFont] = {}
        self._width_cache: dict[tuple[int, str, str], float] = {}
        self._ascent_cache: dict[tuple[int, str], int] = {}

    def get(self, size: int, role: str = "regular") -> ImageFont.FreeTypeFont:
        key = (size, role)
        if key not in self._fonts:
            path, idx = self.specs.get(role, self.specs["regular"])
            self._fonts[key] = ImageFont.truetype(path, size, index=idx)
        return self._fonts[key]

    def text_width(self, s: str, size: int, role: str = "regular") -> float:
        key = (size, role, s)
        val = self._width_cache.get(key)
        if val is None:
            font = self.get(size, role)
            val = float(font.getlength(s))
            self._width_cache[key] = val
        return val

    def ink_top_offset(self, size: int, role: str = "regular") -> int:
        """Offset from font top to CJK ink top so line tops align cleanly."""
        key = (size, role)
        val = self._ascent_cache.get(key)
        if val is None:
            font = self.get(size, role)
            bbox = font.getbbox("国")
            val = int(bbox[1]) if bbox else 0
            self._ascent_cache[key] = val
        return val


# ---------------------------------------------------------------------------
# Markdown Cleaning & Parsing (consistent with render_cards.py & md2scroll)
# ---------------------------------------------------------------------------

def strip_frontmatter(text: str) -> str:
    if text.startswith("---\n"):
        parts = text.split("---\n", 2)
        if len(parts) == 3:
            return parts[2]
    elif text.startswith("---\r\n"):
        parts = text.split("---\r\n", 2)
        if len(parts) == 3:
            return parts[2]
    return text


def extract_article_markdown(raw_text: str) -> str:
    """Keep only publishable article body (strip YAML frontmatter, 发布配套, 改写自检)."""
    content = strip_frontmatter(raw_text).strip()
    for heading in ("发布配套", "改写自检"):
        pattern = rf"\n(?:---\s*\n+)?##\s+{heading}\b.*"
        content = re.split(pattern, content, maxsplit=1, flags=re.DOTALL)[0].strip()
    # Strip trailing dangling horizontal rules
    content = re.sub(r"(?:\n+---+\s*)+$", "", content).strip()
    return content


INLINE_PATTERN = re.compile(
    r"(\*\*|__)(.+?)\1|`([^`]+)`|(?<![\*\w])[\*_](?!\s)(.+?)(?<!\s)[\*_](?![\*\w])"
)


def parse_inline(text: str) -> list[tuple[str, bool]]:
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    runs: list[tuple[str, bool]] = []
    pos = 0
    for m in INLINE_PATTERN.finditer(text):
        if m.start() > pos:
            runs.append((text[pos : m.start()], False))
        if m.group(2) is not None:
            runs.append((m.group(2), True))
        elif m.group(3) is not None:
            runs.append((m.group(3), False))
        else:
            runs.append((m.group(4), False))
        pos = m.end()
    if pos < len(text):
        runs.append((text[pos:], False))
    return [r for r in runs if r[0]]


def parse_markdown(md: str) -> list[dict[str, str]]:
    blocks: list[dict[str, str]] = []
    para: list[str] = []
    kind: str | None = None

    def flush() -> None:
        nonlocal para, kind
        if para:
            joined = ""
            for ln in para:
                if joined and re.search(r"[A-Za-z0-9,.;:!?]$", joined) and re.match(r"^[A-Za-z0-9]", ln):
                    joined += " "
                joined += ln
            blocks.append({"type": kind or "para", "text": joined})
        para = []
        kind = None

    in_code = False
    for raw in md.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        s = line.strip()
        if s.startswith("```"):
            flush()
            in_code = not in_code
            continue
        if in_code:
            blocks.append({"type": "code", "text": line})
            continue
        if not s:
            flush()
            continue
        m = re.match(r"^(#{1,6})\s+(.*?)\s*#*$", s)
        if m:
            flush()
            blocks.append({"type": "h" + str(len(m.group(1))), "text": m.group(2)})
            continue
        if re.match(r"^([-*_])(\s*\1){2,}$", s):
            flush()
            blocks.append({"type": "hr", "text": ""})
            continue
        m = re.match(r"^[-*+]\s+(.*)$", s)
        if m:
            flush()
            blocks.append({"type": "ul", "text": m.group(1)})
            continue
        m = re.match(r"^(\d+)[.)]\s+(.*)$", s)
        if m:
            flush()
            blocks.append({"type": "ol", "text": m.group(2), "num": m.group(1)})
            continue
        m = re.match(r"^>\s?(.*)$", s)
        if m:
            if kind != "quote":
                flush()
                kind = "quote"
            if m.group(1).strip():
                para.append(m.group(1).strip())
            else:
                flush()
                kind = "quote"
            continue
        if kind == "quote":
            flush()
        para.append(s)
    flush()

    for i, b in enumerate(blocks):
        if b["type"] == "quote" and i > 0 and blocks[i - 1]["type"] == "h1":
            b["type"] = "subtitle"
    return blocks


# ---------------------------------------------------------------------------
# CJK-Aware Tokenization, Line Wrapping & Layout
# ---------------------------------------------------------------------------

def is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (
        (0x2E80 <= o <= 0x9FFF)
        or (0xF900 <= o <= 0xFAFF)
        or (0xFF00 <= o <= 0xFFEF)
        or (0x3000 <= o <= 0x303F)
        or (0x20000 <= o <= 0x2FFFF)
        or (ch in NO_START)
        or (ch in NO_END)
    )


def tokenize(runs: list[tuple[str, bool]]) -> list[list]:
    toks: list[list] = []
    for text, bold in runs:
        buf = ""
        for ch in text:
            if toks and buf == "" and ch in "—…" and toks[-1][0].endswith(ch):
                toks[-1][0] += ch
                continue
            if ch == " " or is_cjk(ch):
                if buf:
                    toks.append([buf, bold])
                    buf = ""
                toks.append([ch, bold])
            else:
                buf += ch
        if buf:
            toks.append([buf, bold])
    return toks


def wrap_tokens(toks: list[list], width: float, measure) -> list[list[list]]:
    lines: list[list[list]] = []
    cur: list[list] = []
    w = 0.0
    for t in toks:
        tw = measure(t)
        if cur and w + tw > width and t[0] != " ":
            carry: list[list] = []
            if t[0][0] in NO_START and len(cur) > 1:
                carry = [cur.pop()]
                while len(cur) > 1 and carry[0][0][0] in NO_START:
                    carry.insert(0, cur.pop())
            while len(cur) > 1 and cur[-1][0] in NO_END:
                carry.insert(0, cur.pop())
            while cur and cur[-1][0] == " ":
                cur.pop()
            lines.append(cur)
            cur = carry
            w = sum(measure(x) for x in cur)
        if not cur and t[0] == " ":
            continue
        cur.append(t)
        w += tw
    while cur and cur[-1][0] == " ":
        cur.pop()
    if cur:
        lines.append(cur)
    return lines


def wrap_tokens_balanced(toks: list[list], width: float, measure) -> list[list[list]]:
    """Wrap tokens into lines, balancing short 2-3 line headings so no 1-3 char orphan dangles at the end."""
    lines = wrap_tokens(toks, width, measure)
    if len(lines) < 2 or len(lines) > 4:
        return lines

    def line_text_len(ln: list[list]) -> int:
        return sum(len(t[0].strip()) for t in ln)

    last_w = sum(measure(t) for t in lines[-1])
    if line_text_len(lines[-1]) > 4 and last_w >= width * 0.42:
        return lines

    # For 2-line headings, prefer breaking right after major Chinese punctuation if both halves fit
    if len(lines) == 2:
        total_w = sum(measure(t) for t in toks)
        best_split = None
        best_diff = 1e9
        acc_w = 0.0
        for idx, tok in enumerate(toks[:-1]):
            acc_w += measure(tok)
            if tok[0] in ("，", "：", "、", "？", "！", "；"):
                left_w = acc_w
                right_w = total_w - acc_w
                if left_w <= width and right_w <= width and line_text_len(toks[: idx + 1]) >= 4 and line_text_len(toks[idx + 1 :]) >= 4:
                    diff = abs(left_w - right_w)
                    if diff < best_diff:
                        best_diff = diff
                        best_split = idx + 1
        if best_split is not None:
            return [toks[:best_split], toks[best_split:]]

    # Otherwise binary search a narrower wrap width that preserves line count while balancing line lengths
    target_lines = len(lines)
    lo = width * 0.42
    hi = width
    best = lines
    for _ in range(12):
        mid = (lo + hi) / 2.0
        cand = wrap_tokens(toks, mid, measure)
        if len(cand) <= target_lines:
            best = cand
            hi = mid
        else:
            lo = mid
    return best


def choose_h1_size_base(title_text: str, c: Config) -> int:
    """Start from a bold, high-impact H1 ceiling (720p base); pixel auto-fit sizes it cleanly."""
    if c.title_size_base > 0:
        return c.title_size_base
    clean_len = len(re.sub(r"\s+", "", title_text))
    if clean_len <= 10:
        return 96      # 144px at 1080p
    if clean_len <= 18:
        return 88      # 132px at 1080p
    if clean_len <= 24:
        return 84      # 126px at 1080p
    return 78          # 117px at 1080p


def split_main_and_subtitle(title_text: str) -> tuple[str, str]:
    """Split a long title into punchy Main Hook + Subtitle on `：` / `？` / `！` for visual hierarchy."""
    if "\n" in title_text:
        return title_text, ""
    clean = title_text.strip()
    if len(clean) < 18:
        return clean, ""
    for sep in ("：", "？", "！"):
        idx = clean.find(sep)
        if idx != -1:
            left = clean[: idx + (0 if sep == "：" else 1)].strip()
            right = clean[idx + 1 :].strip()
            if len(left) >= 8 and len(right) >= 5:
                return left, right
    return clean, ""


PROTECTED_WORDS = (
    "孩子", "休学", "厌学", "复学", "上学", "学校", "学习", "努力学", "努力", "要求", "自我",
    "休学孩子", "休学在家", "在家的", "在家", "自我要求", "要求高", "很少", "青春期孩子",
    "自信", "内驱", "动力", "青春期", "青春", "父母", "妈妈", "爸爸", "家长", "老师", "高中",
    "初中", "初高中", "重点", "考试", "成绩", "手机", "游戏", "沉迷", "躺平", "摆烂", "心理",
    "情绪", "焦虑", "抑郁", "亲子", "沟通", "关系", "规矩", "规则", "边界", "接纳", "纵容",
    "陪伴", "习惯", "自律", "专注", "写作业", "作业", "叛逆", "顶嘴", "锁门", "关门", "昼夜",
    "颠倒", "作息", "睡眠", "身体", "健康", "未来", "人生", "意义", "价值", "责任", "独立",
    "成长", "能力", "抗挫", "敏感", "脆弱", "内耗", "消耗", "电量", "行动", "方法", "原因",
    "真相", "信号", "前兆", "表现", "特征", "细节", "误区", "陷阱", "怎么办", "为什么", "如何",
    "怎样", "建议", "提醒", "忠告", "趁早", "对照", "自查", "清单", "指南", "攻略", "经验",
    "分享", "过来人", "普通", "平凡", "家庭", "养育", "教育", "方式", "态度", "一句话",
    "三件事", "四步", "六条", "几个", "多少", "不要", "不能", "不会", "不是", "而是", "其实",
    "真的", "一定", "千万", "尽早", "赶紧", "马上", "立刻", "现在", "今天", "昨天", "明天",
    "以后", "将来", "最后", "终于", "原来", "竟然", "居然", "到底", "究竟", "子女", "被养废",
    "养废", "动不起来", "不起来", "但又", "不肯", "骂不醒", "沉迷手机",
    "问题", "手机问题", "最重要", "砸手机", "断网",
)


def _display_units(s: str) -> float:
    return sum(0.56 if ord(ch) < 128 else 1.0 for ch in s)


def _can_break_before(text: str, i: int) -> bool:
    if i <= 0 or i >= len(text):
        return False
    left, right = text[i - 1], text[i]
    if right in NO_START or left in NO_END:
        return False
    if left.isascii() and right.isascii() and (left.isalnum() or left in "%+.-") and (right.isalnum() or right in "%+.-"):
        return False
    if left.isdigit() and right in "条个岁年月日天次点分秒种位":
        return False
    return True


def _split_penalty_at(clean: str, i: int) -> float:
    for w in PROTECTED_WORDS:
        start = clean.find(w)
        while start != -1:
            if start < i < start + len(w):
                return 12.0
            start = clean.find(w, start + 1)
    return 0.0


def _balanced_lines_for_k(clean: str, k: int) -> tuple[list[str], float] | None:
    n = len(clean)
    if k == 1:
        return [clean], 0.0
    positions = [0] + [i for i in range(1, n) if _can_break_before(clean, i)] + [n]
    m = len(positions)
    if m - 1 < k - 1:
        return None
    total_units = _display_units(clean)
    target = total_units / k
    min_units = max(2.5, target * 0.5)
    break_penalty = [0.0] * (n + 1)
    for pos in positions[1:-1]:
        break_penalty[pos] = _split_penalty_at(clean, pos)
    INF = 1e18
    dp: list[list[tuple[float, int]]] = [[(INF, -1) for _ in range(k + 1)] for _ in range(m)]
    dp[0][0] = (0.0, -1)
    for parts in range(1, k + 1):
        for j in range(1, m):
            if parts < k and j == m - 1:
                continue
            if parts == k and j != m - 1:
                continue
            for i in range(j):
                if dp[i][parts - 1][0] >= INF:
                    continue
                seg = clean[positions[i]:positions[j]]
                units = _display_units(seg)
                if units < min_units:
                    continue
                cost = dp[i][parts - 1][0] + (units - target) ** 2
                if parts < k:
                    cost += break_penalty[positions[j]]
                    if seg and seg[-1] in "，。；：！？、,.!?;:":
                        cost -= 0.05
                if cost < dp[j][parts][0]:
                    dp[j][parts] = (cost, i)
    if dp[m - 1][k][0] >= INF:
        return None
    segs: list[str] = []
    j, parts = m - 1, k
    while parts > 0:
        i = dp[j][parts][1]
        segs.append(clean[positions[i]:positions[j]])
        j = i
        parts -= 1
    segs.reverse()
    return segs, dp[m - 1][k][0]


def split_h1_phrase_lines(
    title_text: str,
    max_chars: int = 13,
    width: float = 894.0,
    max_height: float = 600.0,
) -> list[str]:
    """Balanced H1 wrapping: ignore punctuation-forced breaks, avoid tiny lines, maximize title size."""
    if "\n" in title_text:
        return [p.strip() for p in title_text.splitlines() if p.strip()]
    clean = title_text.strip()
    if not clean:
        return [title_text]
    best: tuple[float, float, list[str]] | None = None
    for k in range(1, min(6, len(clean)) + 1):
        res = _balanced_lines_for_k(clean, k)
        if not res:
            continue
        lines, cost = res
        max_units = max(_display_units(l) for l in lines)
        est = min(width / max(1.0, max_units * 1.02), max_height / (k * 1.34))
        if best is None or est > best[0] + 0.75 or (abs(est - best[0]) <= 0.75 and cost < best[1] - 0.01):
            best = (est, cost, lines)
    return best[2] if best else [clean]


def fit_h1_lines_and_size(
    title_text: str,
    width: float,
    initial_size: int,
    min_size: int,
    fm: FontManager,
    allow_shrink: bool = True,
    role: str = "h1",
    max_chars: int = 13,
    max_block_height: float = 600.0,
) -> tuple[list[list[list]], int]:
    """Guarantee every semantic H1 line fits on 1 visual line via real pixel measurement.

    Allows slight optical overhang on trailing CJK punctuation so titles scale noticeably bigger.
    """
    phrase_lines = split_h1_phrase_lines(
        title_text,
        max_chars=max_chars,
        width=width,
        max_height=max_block_height,
    )
    size = initial_size

    def effective_line_width(s: str, sz: int) -> float:
        raw_w = fm.text_width(s, sz, role)
        # Full-width CJK punctuation has ~40% trailing blank whitespace inside its glyph box
        if s and s[-1] in ("，", "：", "？", "！", "。", "、", "；"):
            return raw_w - sz * 0.28
        return raw_w

    def max_line_width(lines_str: list[str], sz: int) -> float:
        return max((effective_line_width(s, sz) for s in lines_str), default=0.0)

    if allow_shrink:
        while size > min_size and max_line_width(phrase_lines, size) > width:
            size -= 1

    # If any clause STILL exceeds width at min_size (e.g. unusually wide text), split it cleanly
    if max_line_width(phrase_lines, size) > width:
        tight_max = max(6, int(width // (size * 1.02)))
        phrase_lines = split_h1_phrase_lines(title_text, max_chars=tight_max)
        if allow_shrink:
            size = initial_size
            while size > min_size and max_line_width(phrase_lines, size) > width:
                size -= 1

    def measure_h1(t) -> float:
        return fm.text_width(t[0], size, role)

    # Expand wrap width slightly for optical punctuation hang so already-fitted phrase never re-wraps
    wrap_limit = width + size * 0.34
    rendered_lines: list[list[list]] = []
    for pl in phrase_lines:
        toks = tokenize(parse_inline(pl))
        rendered_lines.extend(wrap_tokens_balanced(toks, wrap_limit, measure_h1))
    return rendered_lines, size


def layout_blocks(blocks: list[dict[str, str]], c: Config, fm: FontManager) -> tuple[list[dict], int]:
    body = c.font_size
    first_h1_text = next((b["text"] for b in blocks if b["type"] == "h1"), "")
    first_main, _ = split_main_and_subtitle(first_h1_text)
    h1_size = c.sx(choose_h1_size_base(first_main, c))
    styles = {
        "h1": {"size": h1_size, "bold": True, "color": c.title_color, "pitch": c.title_line_height, "gap": c.sx(54)},
        "h2": {"size": int(body * 1.28), "bold": True, "color": c.h2_color, "pitch": 1.45, "gap": c.sx(46)},
        "h3": {"size": int(body * 1.12), "bold": True, "color": c.h2_color, "pitch": 1.42, "gap": c.sx(44)},
        "h4": {"size": body, "bold": True, "color": c.h2_color, "pitch": c.line_height, "gap": c.sx(44)},
        "subtitle": {"size": c.subtitle_size, "bold": False, "color": c.subtitle_color, "pitch": c.line_height, "gap": c.sx(50)},
        "para": {"size": body, "bold": False, "color": c.text_color, "pitch": c.line_height, "gap": c.para_gap},
        "quote": {"size": int(body * 0.94), "bold": False, "color": c.quote_color, "pitch": c.line_height, "gap": c.para_gap, "indent": c.sx(26), "bar": True},
        "ul": {"size": body, "bold": False, "color": c.text_color, "pitch": c.line_height, "gap": c.sx(30), "indent": int(body * 1.2)},
        "ol": {"size": body, "bold": False, "color": c.text_color, "pitch": c.line_height, "gap": c.sx(30), "indent": int(body * 1.6)},
        "code": {"size": int(body * 0.85), "bold": False, "color": c.quote_color, "pitch": 1.4, "gap": c.sx(8), "indent": c.sx(16)},
        "hr": {"size": body, "bold": False, "color": c.quote_color, "pitch": 1.0, "gap": c.para_gap},
    }
    styles["h5"] = styles["h6"] = styles["h4"]

    ops: list[dict] = []
    y = c.text_top
    prev: str | None = None
    prev_last_top = 0
    prev_size = 0

    for b in blocks:
        btype = b["type"]
        st = styles.get(btype, styles["para"])
        size = int(st["size"])
        if prev is not None:
            g = st["gap"] if (prev in ("ul", "ol") and btype in ("ul", "ol")) else styles[prev]["gap"]
            y = prev_last_top + prev_size + int(g)
        if btype == "hr":
            ops.append({"op": "hr", "y": int(y + size * 0.5)})
            prev = "hr"
            prev_last_top = y
            prev_size = size
            continue

        indent = int(st.get("indent", 0))
        deco_indent = 0
        if btype in ("h2", "h3"):
            if c.h2_marker == "dot":
                deco_indent = c.sx(26)
            elif c.h2_marker == "bar":
                deco_indent = c.sx(22)
        x0 = c.margin_left + indent + deco_indent
        width = c.text_width - indent - deco_indent
        is_block_bold = bool(st["bold"])

        def role_for(is_inline_bold: bool, _bt=btype, _bb=is_block_bold) -> str:
            if _bt == "h1":
                return "h1"
            return "bold" if (_bb or is_inline_bold) else "regular"

        def measure(t, _size=size, _rf=role_for) -> float:
            return fm.text_width(t[0], _size, _rf(bool(t[1])))

        if btype == "h1":
            # Give H1 a wider visual canvas (still leaving comfortable right margin clear of platform UI)
            h1_width = min(c.width - c.margin_left - c.sx(76), int(round(width * 1.12)))
            main_title, sub_title = split_main_and_subtitle(b["text"])
            min_h1_size = max(int(round(body * 1.32)), c.sx(46))
            main_lines, fitted_size = fit_h1_lines_and_size(
                title_text=main_title,
                width=h1_width,
                initial_size=size,
                min_size=min_h1_size,
                fm=fm,
                allow_shrink=(c.title_size_base == 0),
                role="h1",
                max_chars=13,
                max_block_height=c.sy(400),
            )
            size = fitted_size
            pitch = int(round(size * float(st["pitch"])))

            for li, ln in enumerate(main_lines):
                is_last = li == len(main_lines) - 1
                ws = [fm.text_width(t[0], size, "h1") for t in ln]
                line_w = sum(ws)
                if line_w > 0 and c.h1_bar_style != "none":
                    # Trim trailing CJK punctuation blank space from highlight bar right edge
                    bar_w = line_w - (size * 0.26 if ln and ln[-1][0] in ("，", "：", "？", "！", "。") else 0.0)
                    pad_x = c.sx(7)
                    bar_y1 = int(y + size * 0.56)
                    bar_y2 = int(y + size * 1.04)
                    ops.append({
                        "op": "h1_bar",
                        "x1": int(x0 - pad_x),
                        "y1": bar_y1,
                        "x2": int(x0 + bar_w + pad_x),
                        "y2": bar_y2,
                    })
                x = float(x0)
                for i, t in enumerate(ln):
                    ops.append({
                        "op": "text",
                        "x": x,
                        "y": y,
                        "s": t[0],
                        "size": size,
                        "role": "h1",
                        "color": st["color"],
                        "shadow": True,
                    })
                    x += ws[i]
                if not is_last:
                    y += pitch

            if sub_title:
                sub_gap = max(c.sx(18), int(round(size * 0.34)))
                y = y + size + sub_gap
                sub_indent = c.sx(20)
                sub_x0 = x0 + sub_indent
                sub_width = h1_width - sub_indent
                sub_init = max(int(round(body * 1.12)), int(round(size * 0.72)))
                sub_min = max(int(round(body * 0.98)), c.sx(34))
                sub_lines, sub_size = fit_h1_lines_and_size(
                    title_text=sub_title,
                    width=sub_width,
                    initial_size=sub_init,
                    min_size=sub_min,
                    fm=fm,
                    allow_shrink=True,
                    role="bold",
                    max_chars=14,
                    max_block_height=c.sy(240),
                )
                sub_pitch = int(round(sub_size * 1.38))
                sub_first_top = y
                for sli, sln in enumerate(sub_lines):
                    sws = [fm.text_width(t[0], sub_size, "bold") for t in sln]
                    sx_cur = float(sub_x0)
                    for i, t in enumerate(sln):
                        ops.append({
                            "op": "text",
                            "x": sx_cur,
                            "y": y,
                            "s": t[0],
                            "size": sub_size,
                            "role": "bold",
                            "color": c.title_sub_color,
                            "shadow": True,
                        })
                        sx_cur += sws[i]
                    if sli < len(sub_lines) - 1:
                        y += sub_pitch
                ops.append({
                    "op": "accent_bar",
                    "x": int(x0),
                    "y1": int(sub_first_top + sub_size * 0.06),
                    "y2": int(y + sub_size * 0.98),
                    "w": max(5, c.sx(5)),
                })
                size = sub_size

            prev = btype
            prev_last_top = y
            prev_size = size
            continue
        elif btype in ("h2", "h3"):
            runs = parse_inline(b["text"])
            toks = tokenize(runs)
            lines = wrap_tokens_balanced(toks, width, measure)
        else:
            runs = [(b["text"] or " ", False)] if btype == "code" else parse_inline(b["text"])
            toks = tokenize(runs)
            lines = wrap_tokens(toks, width, measure)
        if not lines:
            lines = [[]]
        pitch = int(round(size * float(st["pitch"])))

        if btype in ("ul", "ol"):
            marker = "•" if btype == "ul" else f"{b.get('num', '1')}."
            mx = c.margin_left + (indent * 0.15 if btype == "ul" else 0)
            ops.append({"op": "text", "x": mx, "y": y, "s": marker, "size": size, "role": "regular", "color": st["color"]})

        first_top = y
        if btype == "h2" and c.h2_marker == "dot":
            r = max(5, c.sx(6))
            ops.append({
                "op": "h2_dot",
                "cx": int(c.margin_left + r),
                "cy": int(y + size * 0.60),
                "r": r,
            })
        for li, ln in enumerate(lines):
            is_last = li == len(lines) - 1
            ws = [measure(t) for t in ln]
            line_w = sum(ws)
            extra = width - line_w
            gaps = len(ln) - 1
            use_justify = c.justify and btype != "h1" and not is_last and gaps > 0 and 0 < extra < size * 2.5
            add = (extra / gaps) if use_justify else 0.0

            if btype == "h1" and line_w > 0:
                # Signature low-key warm highlight bar under lower 38% of each H1 line
                pad_x = c.sx(6)
                bar_y1 = int(y + size * 0.62)
                bar_y2 = int(y + size * 1.04)
                ops.append({
                    "op": "h1_bar",
                    "x1": int(x0 - pad_x),
                    "y1": bar_y1,
                    "x2": int(x0 + line_w + pad_x),
                    "y2": bar_y2,
                })

            x = float(x0)
            for i, t in enumerate(ln):
                r = role_for(bool(t[1]))
                color = c.bold_text_color if (btype in ("para", "ul", "ol") and bool(t[1])) else st["color"]
                ops.append({
                    "op": "text",
                    "x": x,
                    "y": y,
                    "s": t[0],
                    "size": size,
                    "role": r,
                    "color": color,
                    "shadow": (btype == "h1"),
                })
                x += ws[i] + add
            if not is_last:
                y += pitch

        if btype in ("h2", "h3") and c.h2_marker == "bar":
            ops.append({
                "op": "h2_bar",
                "x": int(c.margin_left),
                "y1": int(first_top - size * 0.06),
                "y2": int(y + size * 1.12),
                "w": max(4, c.sx(6)),
            })

        if st.get("bar"):
            ops.append({
                "op": "bar",
                "x": c.margin_left,
                "y1": int(first_top - size * 0.1),
                "y2": int(y + size * 1.1),
                "w": max(3, c.sx(5)),
            })

        prev = btype
        prev_last_top = y
        prev_size = size

    last_bottom = (prev_last_top + prev_size) if prev else c.text_top
    return ops, int(last_bottom)


# ---------------------------------------------------------------------------
# Master Canvas Rendering (Header + Text Pre-composite)
# ---------------------------------------------------------------------------

def render_header_array(img_path: Path, c: Config) -> np.ndarray:
    """Aspect-fill crop header image to (header_height, width, 3) with smoothstep fade into bg."""
    bg_rgb = np.array(hex_to_rgb(c.bg), dtype=np.float32)
    with Image.open(img_path) as im:
        im = im.convert("RGB")
        iw, ih = im.size
        W, Hh = c.width, c.header_height
        sc = max(W / iw, Hh / ih)
        rw = max(W, int(round(iw * sc)))
        rh = max(Hh, int(round(ih * sc)))
        resized = im.resize((rw, rh), Image.Resampling.LANCZOS)
        x0 = (rw - W) // 2
        y0 = int((rh - Hh) * c.image_anchor)
        y0 = max(0, min(rh - Hh, y0))
        cropped = resized.crop((x0, y0, x0 + W, y0 + Hh))

    arr = np.asarray(cropped, dtype=np.float32)
    start = int(Hh * c.fade_start)
    if start < Hh:
        yy = np.arange(start, Hh, dtype=np.float32)
        t = (yy - start) / max(1.0, float(Hh - start))
        t = t * t * (3.0 - 2.0 * t)  # cubic smoothstep
        alpha = t[:, None, None]
        arr[start:Hh] = arr[start:Hh] * (1.0 - alpha) + bg_rgb[None, None, :] * alpha

    return np.clip(np.rint(arr), 0, 255).astype(np.uint8)


def draw_brand_label(canvas: Image.Image, c: Config, fm: FontManager) -> None:
    """Draw a persona signature chip at the top-left of the cover strip."""
    if c.brand_style == "none" or not c.brand_label:
        return
    draw = ImageDraw.Draw(canvas, "RGBA")
    size = c.sx(21)
    role = "regular"
    font = fm.get(size, role)
    tw = int(round(fm.text_width(c.brand_label, size, role)))
    top_off = fm.ink_top_offset(size, role)
    x = c.sx(48)
    y = c.sx(50)

    if c.brand_style == "pill":
        pad_l, pad_r, pad_v = c.sx(42), c.sx(20), c.sx(9)
        h = size + pad_v * 2
        draw.rounded_rectangle(
            [x, y, x + pad_l + tw + pad_r, y + h],
            radius=h // 2,
            fill=(36, 25, 19, 186),
        )
        r = max(4, c.sx(5))
        cy = y + h // 2
        cx = x + c.sx(18)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(224, 134, 82, 250))
        draw.text((x + pad_l, cy - size // 2 - top_off), c.brand_label, font=font, fill=(248, 235, 222, 246))
    elif c.brand_style == "rule":
        pad_l, pad_r, pad_v = c.sx(18), c.sx(18), c.sx(9)
        h = size + pad_v * 2
        draw.rectangle(
            [x, y, x + pad_l + tw + pad_r, y + h],
            fill=(11, 23, 25, 192),
        )
        bar_w = max(4, c.sx(5))
        draw.rectangle([x, y, x + bar_w, y + h], fill=(143, 181, 160, 242))
        cy = y + h // 2
        draw.text((x + pad_l, cy - size // 2 - top_off), c.brand_label, font=font, fill=(217, 233, 226, 246))


def render_master_strip(
    ops: list[dict],
    total_h: int,
    c: Config,
    fm: FontManager,
    header_path: Path | None,
) -> np.ndarray:
    """Pre-render the entire tall RGB canvas (bg + header + text) once."""
    bg_rgb = hex_to_rgb(c.bg)
    canvas = Image.new("RGB", (c.width, total_h), bg_rgb)

    if header_path is not None:
        hdr_arr = render_header_array(header_path, c)
        hdr_img = Image.fromarray(hdr_arr)
        canvas.paste(hdr_img, (0, 0))
        draw_brand_label(canvas, c, fm)

    draw = ImageDraw.Draw(canvas, "RGBA")
    hr_h = max(1, int(round(2 * c.kx)))
    quote_bar_fill = (255, 255, 255, 70)
    hr_fill = (255, 255, 255, 60)
    if c.theme == "taotao":
        quote_bar_fill = (224, 150, 110, 150)
        hr_fill = (255, 238, 220, 52)
    elif c.theme == "lilaoshi":
        quote_bar_fill = (143, 181, 160, 150)
        hr_fill = (143, 181, 160, 46)

    for o in ops:
        op = o["op"]
        if op == "h1_bar":
            if c.h1_bar_style == "underline":
                underline_h = max(3, c.sx(4))
                draw.rectangle(
                    [o["x1"], o["y2"] - underline_h, o["x2"], o["y2"]],
                    fill=c.title_accent_rgba,
                )
            elif c.theme == "taotao":
                draw.rounded_rectangle(
                    [o["x1"], o["y1"], o["x2"], o["y2"]],
                    radius=max(4, c.sx(8)),
                    fill=c.title_highlight_rgba,
                )
            else:
                draw.rectangle(
                    [o["x1"], o["y1"], o["x2"], o["y2"]],
                    fill=c.title_highlight_rgba,
                )
        elif op == "h2_dot":
            draw.ellipse(
                [o["cx"] - o["r"], o["cy"] - o["r"], o["cx"] + o["r"], o["cy"] + o["r"]],
                fill=c.title_accent_rgba,
            )
        elif op == "h2_bar":
            draw.rectangle(
                [o["x"], o["y1"], o["x"] + o["w"], o["y2"]],
                fill=c.title_accent_rgba,
            )
        elif op == "text":
            size = int(o["size"])
            role = str(o.get("role", "regular"))
            font = fm.get(size, role)
            top_off = fm.ink_top_offset(size, role)
            rgb = hex_to_rgb(o["color"])
            tx, ty = o["x"], o["y"] - top_off
            if o.get("shadow"):
                sh = max(3, c.sx(3))
                if c.theme == "lilaoshi":
                    draw.text((tx, ty + sh + 1), o["s"], font=font, fill=(6, 14, 15, 190))
                    draw.text((tx + sh, ty + sh), o["s"], font=font, fill=(6, 14, 15, 150))
                else:
                    draw.text((tx, ty + sh + 1), o["s"], font=font, fill=(10, 8, 6, 205))
                    draw.text((tx + sh, ty + sh), o["s"], font=font, fill=(12, 9, 7, 175))
            draw.text((tx, ty), o["s"], font=font, fill=(rgb[0], rgb[1], rgb[2], 255))
        elif op == "accent_bar":
            draw.rectangle(
                [o["x"], o["y1"], o["x"] + o["w"], o["y2"]],
                fill=c.title_accent_rgba,
            )
        elif op == "bar":
            draw.rectangle(
                [o["x"], o["y1"], o["x"] + o["w"], o["y2"]],
                fill=quote_bar_fill,
            )
        elif op == "hr":
            draw.rectangle(
                [c.margin_left, o["y"], c.margin_left + c.text_width, o["y"] + hr_h],
                fill=hr_fill,
            )

    arr = np.asarray(canvas, dtype=np.uint8).copy()

    # Subtle 3-tap vertical anti-flicker filter on body text region (below header)
    # Prevents interline twitter while keeping header photo 100% crisp
    if c.vertical_aa > 0.0:
        aa_start = c.header_height if header_path is not None else 1
        aa_start = max(1, min(aa_start, total_h - 2))
        if total_h - aa_start > 4:
            w = float(c.vertical_aa)
            wc = 1.0 - 2.0 * w
            sub = arr[aa_start - 1 : total_h].astype(np.float32)
            filtered = sub[:-2] * w + sub[1:-1] * wc + sub[2:] * w
            arr[aa_start : total_h - 1] = np.clip(np.rint(filtered), 0, 255).astype(np.uint8)

    return arr


# ---------------------------------------------------------------------------
# Fast Frame Compositor & FFmpeg Streaming Encoder
# ---------------------------------------------------------------------------

class FrameCompositor:
    def __init__(self, strip: np.ndarray, c: Config, has_header: bool) -> None:
        self.strip = strip
        self.c = c
        self.has_header = has_header
        self.bg_rgb = np.array(hex_to_rgb(c.bg), dtype=np.uint8)
        self.bg_f = self.bg_rgb.astype(np.float32)[None, None, :]

        # Bottom mask gradient weights [fade_top .. fade_bottom)
        b_len = max(1, c.fade_bottom - c.fade_top)
        bt = np.linspace(0.0, 1.0, b_len, dtype=np.float32)[:, None, None]
        self.b_alpha = bt
        self.b_inv = 1.0 - bt

        # Top mask gradient weights [clip_top .. clip_top + top_fade)
        t_len = max(1, c.top_fade)
        tt = np.linspace(1.0, 0.0, t_len, dtype=np.float32)[:, None, None]
        self.t_alpha = tt

        # Smoothly activate top mask as text approaches clip_top (so header scrolls freely first)
        self.top_mask_start_s = max(0, c.text_top - c.clip_top - c.top_fade - c.sy(80))
        self.top_mask_full_s = max(self.top_mask_start_s + 1, c.text_top - c.clip_top - c.top_fade)

        self.buf = np.empty((c.height, c.width, 3), dtype=np.uint8)
        self._tmp16_a = np.empty((c.height, c.width, 3), dtype=np.uint16)
        self._tmp16_b = np.empty((c.height, c.width, 3), dtype=np.uint16)

    def compose(self, s: float) -> np.ndarray:
        c = self.c
        if c.subpixel:
            s0 = int(math.floor(s))
            frac = s - s0
            w1 = int(round(frac * 256.0))
            if w1 <= 0 or s0 + c.height + 1 > self.strip.shape[0]:
                np.copyto(self.buf, self.strip[s0 : s0 + c.height])
            elif w1 >= 256:
                np.copyto(self.buf, self.strip[s0 + 1 : s0 + 1 + c.height])
            else:
                w0 = 256 - w1
                # Fast zero-alloc fixed-point vertical linear interpolation (silky 60fps, zero judder)
                np.multiply(self.strip[s0 : s0 + c.height], np.uint16(w0), out=self._tmp16_a, casting="unsafe")
                np.multiply(self.strip[s0 + 1 : s0 + 1 + c.height], np.uint16(w1), out=self._tmp16_b, casting="unsafe")
                self._tmp16_a += self._tmp16_b
                self._tmp16_a += 128
                np.right_shift(self._tmp16_a, 8, out=self._tmp16_a)
                np.copyto(self.buf, self._tmp16_a, casting="unsafe")
        else:
            s_int = int(round(s))
            np.copyto(self.buf, self.strip[s_int : s_int + c.height])

        # Bottom fade + solid bottom safe area
        ft, fb = c.fade_top, c.fade_bottom
        if fb > ft:
            seg = self.buf[ft:fb].astype(np.float32)
            blended = seg * self.b_inv + self.bg_f * self.b_alpha
            self.buf[ft:fb] = np.clip(np.rint(blended), 0, 255).astype(np.uint8)
        if fb < c.height:
            self.buf[fb : c.height] = self.bg_rgb

        # Top fade mask (active immediately if no header, or ramped smoothly once text nears clip_top)
        if not self.has_header:
            top_strength = 1.0
        elif s <= self.top_mask_start_s:
            top_strength = 0.0
        elif s >= self.top_mask_full_s:
            top_strength = 1.0
        else:
            top_strength = (s - self.top_mask_start_s) / float(self.top_mask_full_s - self.top_mask_start_s)

        if top_strength > 0.0:
            ct = c.clip_top
            tf_end = min(c.height, ct + c.top_fade)
            if top_strength >= 0.999:
                self.buf[0:ct] = self.bg_rgb
                if tf_end > ct:
                    seg = self.buf[ct:tf_end].astype(np.float32)
                    a = self.t_alpha[: tf_end - ct]
                    self.buf[ct:tf_end] = np.clip(np.rint(seg * (1.0 - a) + self.bg_f * a), 0, 255).astype(np.uint8)
            else:
                seg_top = self.buf[0:ct].astype(np.float32)
                self.buf[0:ct] = np.clip(
                    np.rint(seg_top * (1.0 - top_strength) + self.bg_f * top_strength), 0, 255
                ).astype(np.uint8)
                if tf_end > ct:
                    seg = self.buf[ct:tf_end].astype(np.float32)
                    a = self.t_alpha[: tf_end - ct] * top_strength
                    self.buf[ct:tf_end] = np.clip(np.rint(seg * (1.0 - a) + self.bg_f * a), 0, 255).astype(np.uint8)

        return self.buf


def detect_ffmpeg() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("未检测到 ffmpeg，请先安装（Linux: `apt-get update && apt-get install -y ffmpeg`；macOS: `brew install ffmpeg`）。")
    return path


def detect_encoder(ffmpeg_bin: str, requested: str) -> str:
    if requested == "libx264":
        return "libx264"
    if requested in ("auto", "videotoolbox") and sys.platform == "darwin":
        try:
            out = subprocess.check_output([ffmpeg_bin, "-hide_banner", "-encoders"], text=True, stderr=subprocess.DEVNULL)
            if "h264_videotoolbox" in out:
                return "h264_videotoolbox"
        except Exception:
            pass
    return "libx264"


def encode_video(
    compositor: FrameCompositor,
    smax: int,
    dur: float,
    out_path: Path,
    c: Config,
    bgm_path: Path | None = None,
) -> dict:
    ffmpeg_bin = detect_ffmpeg()
    encoder = detect_encoder(ffmpeg_bin, c.encoder)
    nframes = int(round(dur * c.fps))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".tmp.mp4")

    def build_cmd(enc: str) -> list[str]:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel", "error",
            "-f", "rawvideo",
            "-pix_fmt", "rgb24",
            "-s", f"{c.width}x{c.height}",
            "-r", str(c.fps),
            "-i", "pipe:0",
        ]
        if bgm_path is not None:
            cmd.extend(["-stream_loop", "-1", "-i", str(bgm_path)])

        if enc == "h264_videotoolbox":
            br = f"{c.bitrate_mbps:.1f}M"
            max_br = f"{max(c.bitrate_mbps * 1.6, 8.0):.1f}M"
            cmd.extend([
                "-c:v", "h264_videotoolbox",
                "-profile:v", "high",
                "-b:v", br,
                "-maxrate", max_br,
                "-g", str(c.fps * 2),
                "-pix_fmt", "yuv420p",
            ])
        else:
            cmd.extend([
                "-c:v", "libx264",
                "-preset", "medium",
                "-crf", "16",
                "-profile:v", "high",
                "-g", str(c.fps * 2),
                "-pix_fmt", "yuv420p",
            ])

        if bgm_path is not None:
            fade_start = max(0.0, dur - 2.0)
            cmd.extend([
                "-map", "0:v:0",
                "-map", "1:a:0",
                "-af", f"afade=t=out:st={fade_start:.2f}:d=2.0",
                "-c:a", "aac",
                "-b:a", "128k",
                "-ar", "48000",
                "-ac", "2",
                "-t", f"{dur:.4f}",
            ])
        else:
            cmd.append("-an")

        cmd.extend(["-movflags", "+faststart", str(tmp_path)])
        return cmd

    def run_pass(enc: str) -> tuple[bool, str]:
        cmd = build_cmd(enc)
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.stdin is not None and proc.stderr is not None
        prev_key: int = -1
        cached_bytes = b""
        try:
            for i in range(nframes):
                t = i / c.fps
                s_f = min(float(smax), c.speed * max(0.0, t - c.hold_start))
                key = int(round(s_f * 256.0)) if c.subpixel else int(round(s_f))
                if key != prev_key:
                    frame = compositor.compose(s_f)
                    cached_bytes = frame.tobytes()
                    prev_key = key
                proc.stdin.write(cached_bytes)
            proc.stdin.close()
        except BrokenPipeError:
            pass
        stderr_out = proc.stderr.read().decode("utf-8", errors="replace").strip()
        rc = proc.wait()
        return rc == 0, stderr_out

    t0 = time.perf_counter()
    ok, err = run_pass(encoder)
    if not ok and encoder == "h264_videotoolbox" and c.encoder == "auto":
        print(f"[warn] h264_videotoolbox 编码失败（{err}），自动降级到 libx264 ...", file=sys.stderr)
        encoder = "libx264"
        ok, err = run_pass(encoder)

    if not ok:
        if tmp_path.exists():
            tmp_path.unlink()
        raise RuntimeError(f"FFmpeg 编码失败（encoder={encoder}）：{err}")

    tmp_path.replace(out_path)
    elapsed = time.perf_counter() - t0
    size_mb = out_path.stat().st_size / (1024 * 1024)
    return {
        "output": str(out_path),
        "encoder": encoder,
        "resolution": f"{c.width}x{c.height}",
        "fps": c.fps,
        "duration_sec": round(dur, 2),
        "frames": nframes,
        "hold_start_sec": c.hold_start,
        "hold_end_sec": c.hold_end,
        "size_mb": round(size_mb, 2),
        "render_sec": round(elapsed, 2),
        "speed_x": round(dur / max(elapsed, 0.01), 2),
    }


def save_preview_sheet(compositor: FrameCompositor, smax: int, c: Config, preview_path: Path) -> None:
    """Save a 3-panel side-by-side preview (start / mid / end) for quick visual QA."""
    samples = [0, smax // 2, smax]
    thumb_w = 450
    thumb_h = int(round(thumb_w * c.height / c.width))
    gap = 24
    sheet = Image.new("RGB", (thumb_w * 3 + gap * 4, thumb_h + gap * 2), (24, 22, 20))
    for idx, s in enumerate(samples):
        frame = compositor.compose(s)
        im = Image.fromarray(frame).resize((thumb_w, thumb_h), Image.Resampling.LANCZOS)
        sheet.paste(im, (gap + idx * (thumb_w + gap), gap))
    sheet.save(preview_path, quality=90)


# ---------------------------------------------------------------------------
# Auto-Discovery Helpers & CLI
# ---------------------------------------------------------------------------

def discover_sibling_header(draft_path: Path) -> Path | None:
    stem = draft_path.stem
    # Bundle mode (`<bundle_dir>/成稿.md`) checks `头图.*` first; legacy flat checks `<stem>_头图.*` first
    prefixes = ["头图", f"{stem}_头图"] if stem == "成稿" else [f"{stem}_头图", "头图"]
    for prefix in prefixes:
        for ext in HEADER_EXTS:
            cand = draft_path.with_name(f"{prefix}{ext}")
            if cand.exists():
                return cand
    return None


def render_one(
    draft_path: Path,
    out_path: Path | None,
    header_path: Path | None,
    no_header: bool,
    bgm_path: Path | None,
    preview: bool,
    c: Config,
    fm: FontManager,
) -> dict:
    raw = draft_path.read_text(encoding="utf-8")
    body_md = extract_article_markdown(raw)
    if not body_md:
        raise ValueError(f"正文为空：{draft_path}")

    resolved_header: Path | None = None
    if not no_header:
        if header_path is not None:
            if not header_path.exists():
                raise FileNotFoundError(f"指定的头图不存在：{header_path}")
            resolved_header = header_path
        else:
            resolved_header = discover_sibling_header(draft_path)

    blocks = parse_markdown(body_md)
    ops, last_bottom = layout_blocks(blocks, c, fm)

    # Adjust top start cleanly if no header image is used
    if resolved_header is None:
        shift = c.text_top - c.sy(220)
        if shift > 0:
            for o in ops:
                if "y" in o:
                    o["y"] -= shift
                if "y1" in o:
                    o["y1"] -= shift
                    o["y2"] -= shift
            last_bottom -= shift

    smax = max(0, last_bottom - c.end_y)
    total_h = max(c.height + smax + 64, last_bottom + c.height + 64)
    dur = c.hold_start + (smax / c.speed if smax > 0 else 0.0) + c.hold_end
    dur = round(dur * c.fps) / c.fps

    strip = render_master_strip(ops, total_h, c, fm, resolved_header)
    compositor = FrameCompositor(strip, c, has_header=(resolved_header is not None))

    default_out_name = "滚动视频.mp4" if draft_path.stem == "成稿" else f"{draft_path.stem}_滚动视频.mp4"
    final_out = out_path if out_path is not None else draft_path.with_name(default_out_name)

    if preview:
        preview_path = final_out.with_name(f"{final_out.stem}_preview.jpg")
        save_preview_sheet(compositor, smax, c, preview_path)

    stats = encode_video(compositor, smax, dur, final_out, c, bgm_path=bgm_path)
    stats["draft"] = str(draft_path)
    stats["header"] = str(resolved_header) if resolved_header else None
    if preview:
        stats["preview"] = str(final_out.with_name(f"{final_out.stem}_preview.jpg"))
    return stats


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="将人设成稿 Markdown 渲染为 1080p 60fps 竖屏长文滚动视频（MP4）。"
    )
    p.add_argument("inputs", nargs="+", help="一个或多个成稿 .md 文件路径")
    p.add_argument("-o", "--output", default=None, help="输出 MP4 路径（仅单文件输入时有效；默认与成稿同目录 <成稿名>_滚动视频.mp4）")
    p.add_argument("--header", default=None, help="头图/封面图路径（留空则自动查找同目录 <成稿名>_头图.{png,jpg,webp}）")
    p.add_argument("--no-header", action="store_true", help="不使用头图（纯文字居中顶部起步）")
    p.add_argument("--bgm", default=None, help="可选背景音乐文件（默认无声）")
    p.add_argument("--res", default="1080x1920", help="视频分辨率，默认 1080x1920")
    p.add_argument("--fps", type=int, default=60, help="帧率，默认 60")
    p.add_argument("--speed", type=float, default=68.0, help="滚动速度（按 720x1280 基准像素/秒，1080p 自动×1.5，默认 68）")
    p.add_argument("--hold-start", type=float, default=0.5, help="开头停留秒数，默认 0.5")
    p.add_argument("--hold-end", type=float, default=5.0, help="结尾停留秒数，默认 5.0")
    p.add_argument("--title-size", type=int, default=0, help="标题字号（720p 基准；默认 0 自动按字数选大标题号）")
    p.add_argument("--font-size", type=int, default=35, help="正文字号（720p 基准，默认 35）")
    p.add_argument("--font-style", choices=["hybrid", "serif", "sans"], default="hybrid", help="字体风格：hybrid（默认，宋体特粗标题+粗黑体防频闪正文）/ serif（全宋体）/ sans（全黑体）")
    p.add_argument("--theme", choices=list(VIDEO_THEMES), default="default", help="人设视觉主题：default（默认暖棕高亮）/ taotao（桃桃妈·暖棕手记）/ lilaoshi（李老师·墨青实操笔记）")
    p.add_argument("--fade-start", type=float, default=0.45, help="头图渐变起点比例（0~1，默认 0.45）")
    p.add_argument("--image-anchor", type=float, default=0.30, help="头图纵向裁剪锚点（0顶~1底，默认 0.30）")
    p.add_argument("--bg", default="#2e2926", help="背景色，默认 #2e2926")
    p.add_argument("--bitrate", type=float, default=12.0, help="硬件编码目标码率 Mbps，默认 12.0")
    p.add_argument("--no-subpixel", action="store_true", help="关闭亚像素平滑滚动（回退整数像素步进）")
    p.add_argument("--vertical-aa", type=float, default=0.08, help="正文垂直防频闪抗锯齿强度（0~0.2，默认 0.08）")
    p.add_argument("--encoder", choices=["auto", "videotoolbox", "libx264"], default="auto", help="编码器选择，默认 auto")
    p.add_argument("--font", default=None, help="自定义常规字体路径")
    p.add_argument("--font-bold", default=None, help="自定义粗体字体路径")
    p.add_argument("--no-justify", action="store_true", help="关闭中文两端对齐")
    p.add_argument("--preview", action="store_true", help="生成三联帧预览图（开头/中段/结尾）用于快速质检")
    return p.parse_args()


def main() -> None:
    ns = parse_args()
    if ns.output and len(ns.inputs) > 1:
        raise SystemExit("错误：批量输入多个文件时不能指定单一 -o/--output。")

    try:
        w_str, h_str = ns.res.lower().split("x")
        width, height = int(w_str), int(h_str)
    except Exception:
        raise SystemExit(f"错误：无效分辨率 `{ns.res}`，格式应为 1080x1920。")

    c = Config(
        width=width,
        height=height,
        fps=ns.fps,
        speed_base=ns.speed,
        hold_start=ns.hold_start,
        hold_end=ns.hold_end,
        title_size_base=ns.title_size,
        font_size_base=ns.font_size,
        font_style=ns.font_style,
        subpixel=not ns.no_subpixel,
        vertical_aa=ns.vertical_aa,
        fade_start=ns.fade_start,
        image_anchor=ns.image_anchor,
        bg=ns.bg,
        bitrate_mbps=ns.bitrate,
        encoder=ns.encoder,
        justify=not ns.no_justify,
    )
    if ns.theme != "default":
        apply_video_theme(c, ns.theme)

    reg_spec, bold_spec, h1_spec = resolve_font_specs(ns.font, ns.font_bold, font_style=c.font_style)
    fm = FontManager(reg_spec, bold_spec, h1_spec=h1_spec)

    bgm_path = Path(ns.bgm).resolve() if ns.bgm else None
    if bgm_path and not bgm_path.exists():
        raise SystemExit(f"错误：背景音乐文件不存在：{bgm_path}")

    header_arg = Path(ns.header).resolve() if ns.header else None

    for raw_in in ns.inputs:
        draft_path = Path(raw_in).resolve()
        if not draft_path.exists():
            raise SystemExit(f"错误：成稿文件不存在：{draft_path}")
        out_path = Path(ns.output).resolve() if ns.output else None
        stats = render_one(
            draft_path=draft_path,
            out_path=out_path,
            header_path=header_arg,
            no_header=ns.no_header,
            bgm_path=bgm_path,
            preview=ns.preview,
            c=c,
            fm=fm,
        )
        print(
            f"OK: {stats['output']} | {stats['resolution']}@{stats['fps']}fps | "
            f"dur={stats['duration_sec']}s (end_hold={stats['hold_end_sec']}s) | "
            f"{stats['size_mb']}MB | encoder={stats['encoder']} | "
            f"time={stats['render_sec']}s ({stats['speed_x']}x) | "
            f"header={stats['header'] or 'none'}"
        )


if __name__ == "__main__":
    main()
