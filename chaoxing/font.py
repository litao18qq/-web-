# -*- coding: utf-8 -*-
"""超星(cxSecretStyle)字体反混淆解码器。

超星页面会给题干/选项加上 ``class="font-cxsecret"``，并把文字替换成一组
"载体字"(carrier)。页面里注入的 ``@font-face`` 字体中，每个载体字对应的字形
其实画的是真正的字。所以 DOM 里拿到的是一串乱字，肉眼看到的却是正常题目。

本模块的思路：
  1. 从页面 CSS 里取出 base64 内嵌字体，解析其 cmap，得到"哪些字是载体字"；
  2. 用 Pillow 把每个载体字按该字体渲染成位图；
  3. 用同款参考字体(思源黑体 CN Normal)把候选汉字渲染成位图，取最相似的即真字。

参考字体很关键：超星这套字体是 Source Han Sans CN Normal(现名
Source Han Sans SC Normal)的子集，字形经过重采样，所以只能靠图像相似度匹配，
用同设计字体做参考时得分通常 >0.95，误判率极低。
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import struct
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 渲染字号(像素)与归一化后的位图边长
RENDER_SIZE = 80
GRID = 32
#: 画布相对字号的倍数，留足空间避免字形被裁掉(裁掉会显著降低匹配度)
PAD = 3
#: 相似度低于该值时标记为"不确定"，方便人工复核
DEFAULT_THRESHOLD = 0.88
#: 与次佳候选差距小于该值时同样标记为不确定(形近字风险)
DEFAULT_MIN_MARGIN = 0.02

BUNDLED_FONT_NAME = "SourceHanSansSC-Normal.otf"

_WIN_FONTS = os.environ.get("WINDIR", r"C:\Windows") + r"\Fonts"
_WIN_FONT_CANDIDATES = [
    "NotoSansSC-VF.ttf",
    "SourceHanSansSC-Normal.otf",
    "SourceHanSansCN-Normal.otf",
    "msyh.ttc",
    "simhei.ttf",
    "Deng.ttf",
]

_FONT_DATA_RE = re.compile(
    r"url\(\s*[\"']?(data:(?:application|font)/(?:x-)?font-(?:ttf|otf)[^\"')]*)", re.I
)
_B64_RE = re.compile(r"base64,([A-Za-z0-9+/=\s]+)", re.I)


# ---------------------------------------------------------------------------
# 极简 sfnt/cmap 解析(只为了知道字体里有哪些字符，不引入 fontTools 依赖)
# ---------------------------------------------------------------------------

def read_cmap_codepoints(data: bytes, _base: int = 0) -> set:
    """返回字体 cmap 里映射到非 0 字形的所有码位。

    同时支持单字体(ttf/otf)与字体集合(ttc，取第一个子字体)。
    """
    if len(data) - _base < 12:
        raise ValueError("字体数据太短，不是有效的 sfnt 文件")
    tag = data[_base:_base + 4]
    if tag == b"ttcf":
        num_fonts = struct.unpack(">I", data[_base + 8:_base + 12])[0]
        if num_fonts < 1:
            raise ValueError("ttcf 字体集合为空")
        offset = struct.unpack(">I", data[_base + 12:_base + 16])[0]
        return read_cmap_codepoints(data, offset)
    if tag not in (b"\x00\x01\x00\x00", b"OTTO", b"true"):
        raise ValueError("不支持的字体格式: %r" % tag)

    num_tables = struct.unpack(">H", data[_base + 4:_base + 6])[0]
    cmap_offset = None
    for i in range(num_tables):
        rec = _base + 12 + i * 16
        if rec + 16 > len(data):
            break
        rec_tag = data[rec:rec + 4]
        rec_offset = struct.unpack(">I", data[rec + 8:rec + 12])[0]
        if rec_tag == b"cmap":
            cmap_offset = rec_offset
            break
    if cmap_offset is None:
        raise ValueError("字体里没有 cmap 表")

    version, num_subtables = struct.unpack(">HH", data[cmap_offset:cmap_offset + 4])
    subtables = []
    for i in range(num_subtables):
        base = cmap_offset + 4 + i * 8
        platform_id, encoding_id, sub_offset = struct.unpack(">HHI", data[base:base + 8])
        subtables.append((platform_id, encoding_id, cmap_offset + sub_offset))

    # 优先 Unicode 全字符集，其次 BMP
    def rank(item):
        platform_id, encoding_id, _ = item
        if platform_id == 3 and encoding_id == 10:
            return 0
        if platform_id == 0 and encoding_id >= 4:
            return 1
        if platform_id == 3 and encoding_id == 1:
            return 2
        if platform_id == 0:
            return 3
        return 9

    codepoints = set()
    for platform_id, encoding_id, offset in sorted(subtables, key=rank):
        fmt = struct.unpack(">H", data[offset:offset + 2])[0]
        try:
            if fmt == 4:
                codepoints = _parse_cmap_format4(data, offset)
            elif fmt == 12:
                codepoints = _parse_cmap_format12(data, offset)
            elif fmt == 0:
                continue
            else:
                continue
        except Exception:
            continue
        if codepoints:
            break
    if not codepoints:
        raise ValueError("无法解析字体 cmap(可能只有 format 0/6 子表)")
    return codepoints


def _parse_cmap_format4(data: bytes, offset: int) -> set:
    seg_count = struct.unpack(">H", data[offset + 6:offset + 8])[0] // 2
    end_base = offset + 14
    start_base = end_base + seg_count * 2 + 2
    delta_base = start_base + seg_count * 2
    range_base = delta_base + seg_count * 2

    result = set()
    for i in range(seg_count):
        end = struct.unpack(">H", data[end_base + i * 2:end_base + i * 2 + 2])[0]
        start = struct.unpack(">H", data[start_base + i * 2:start_base + i * 2 + 2])[0]
        delta = struct.unpack(">h", data[delta_base + i * 2:delta_base + i * 2 + 2])[0]
        range_offset = struct.unpack(">H", data[range_base + i * 2:range_base + i * 2 + 2])[0]
        if start > end or start == 0xFFFF:
            continue
        for cp in range(start, min(end, 0xFFFE) + 1):
            if range_offset == 0:
                glyph = (cp + delta) & 0xFFFF
            else:
                addr = range_base + i * 2 + range_offset + (cp - start) * 2
                if addr + 2 > len(data):
                    continue
                glyph = struct.unpack(">H", data[addr:addr + 2])[0]
                if glyph:
                    glyph = (glyph + delta) & 0xFFFF
            if glyph:
                result.add(cp)
    return result


def _parse_cmap_format12(data: bytes, offset: int) -> set:
    n_groups = struct.unpack(">I", data[offset + 12:offset + 16])[0]
    result = set()
    base = offset + 16
    for i in range(n_groups):
        rec = base + i * 12
        if rec + 12 > len(data):
            break
        start, end, glyph = struct.unpack(">III", data[rec:rec + 12])
        if end < start or end - start > 0x20000:
            continue
        for cp in range(start, end + 1):
            if glyph + (cp - start):
                result.add(cp)
    return result


# ---------------------------------------------------------------------------
# 参考字形库
# ---------------------------------------------------------------------------

def build_charset(kind: str = "common") -> List[str]:
    """构建候选字符集。

    ``common``  —— GB2312 常用字 + ASCII + 中文标点/全角符号(约 7000 字，够用且快)
    ``ext``     —— CJK 基本区全部(约 2 万字，更慢更占内存)
    """
    chars = [chr(c) for c in range(0x20, 0x7F)]
    chars += [chr(c) for c in range(0x3000, 0x3040)]      # 中文标点
    chars += [chr(c) for c in range(0xFF01, 0xFF61)]      # 全角符号
    chars += ["“", "”", "‘", "’", "—", "…", "·", "×", "÷", "°", "√", "℃"]
    if kind == "ext":
        chars += [chr(c) for c in range(0x4E00, 0xA000)]
    else:
        for c in range(0x4E00, 0xA000):
            ch = chr(c)
            try:
                ch.encode("gb2312")
            except UnicodeEncodeError:
                continue
            chars.append(ch)
    seen, out = set(), []
    for ch in chars:
        if ch not in seen:
            seen.add(ch)
            out.append(ch)
    return out


def render_glyph(font: ImageFont.FreeTypeFont, ch: str,
                 size: int = RENDER_SIZE, grid: int = GRID) -> Optional[np.ndarray]:
    """把一个字符渲染成归一化的 grid×grid 灰度向量；空白或越界返回 None。"""
    canvas = size * PAD
    img = Image.new("L", (canvas, canvas), 0)
    ImageDraw.Draw(img).text((canvas // 2, canvas // 2), ch, font=font, fill=255, anchor="mm")
    bbox = img.getbbox()
    if not bbox:
        return None
    left, top, right, bottom = bbox
    # 贴边说明字形没有被完整画进画布，丢弃，否则会严重拉低相似度
    if left <= 0 or top <= 0 or right >= canvas or bottom >= canvas:
        return None
    if right - left < 3 or bottom - top < 3:
        return None
    small = img.crop(bbox).resize((grid, grid), Image.BILINEAR)
    vec = np.asarray(small, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-6:
        return None
    return vec / norm


class GlyphBank:
    """参考字体里每个候选字的归一化位图矩阵，支持磁盘缓存。"""

    def __init__(self, font_path: str, charset: str = "common",
                 size: int = RENDER_SIZE, grid: int = GRID,
                 cache_dir: Optional[str] = None):
        self.font_path = font_path
        self.charset = charset
        self.size = size
        self.grid = grid
        self.cache_dir = cache_dir
        self.labels: List[str] = []
        self.matrix = np.zeros((0, grid * grid), dtype=np.float32)

    # -- 缓存 ------------------------------------------------------------
    def _cache_key(self) -> str:
        try:
            stat = os.stat(self.font_path)
            stamp = "%d-%d" % (stat.st_size, int(stat.st_mtime))
        except OSError:
            stamp = "nostat"
        raw = "|".join([os.path.abspath(self.font_path).lower(), stamp,
                        self.charset, str(self.size), str(self.grid)])
        return "glyphbank-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    def _cache_path(self) -> Optional[str]:
        if not self.cache_dir:
            return None
        return os.path.join(self.cache_dir, self._cache_key() + ".npz")

    def load(self) -> bool:
        path = self._cache_path()
        if not path or not os.path.exists(path):
            return False
        try:
            with np.load(path, allow_pickle=False) as data:
                labels = [str(x) for x in data["labels"]]
                matrix = data["matrix"].astype(np.float32)
        except Exception:
            return False
        if matrix.shape[0] != len(labels) or matrix.shape[1] != self.grid * self.grid:
            return False
        self.labels = labels
        self.matrix = matrix
        return True

    def save(self) -> None:
        path = self._cache_path()
        if not path:
            return
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            np.savez_compressed(
                path,
                labels=np.array(self.labels, dtype="U4"),
                matrix=self.matrix.astype(np.float16),
            )
        except Exception:
            pass  # 缓存失败不影响功能

    # -- 构建 ------------------------------------------------------------
    def build(self, progress=None) -> "GlyphBank":
        font = ImageFont.truetype(self.font_path, self.size)
        labels: List[str] = []
        rows: List[np.ndarray] = []
        for i, ch in enumerate(build_charset(self.charset)):
            vec = render_glyph(font, ch, self.size, self.grid)
            if vec is not None:
                labels.append(ch)
                rows.append(vec)
            if progress and i % 1000 == 0:
                progress(i)
        if not rows:
            raise RuntimeError("参考字体 %s 没有渲染出任何字形" % self.font_path)
        self.labels = labels
        self.matrix = np.vstack(rows)
        return self

    def ensure(self, progress=None) -> "GlyphBank":
        if self.load():
            return self
        self.build(progress=progress)
        self.save()
        return self

    # -- 查询 ------------------------------------------------------------
    def top_k(self, vec: np.ndarray, k: int = 5) -> List[Tuple[str, float]]:
        if not self.labels:
            return []
        scores = self.matrix @ vec
        if k >= len(self.labels):
            order = np.argsort(-scores)
        else:
            part = np.argpartition(-scores, k)[:k]
            order = part[np.argsort(-scores[part])]
        return [(self.labels[i], float(scores[i])) for i in order[:k]]


# ---------------------------------------------------------------------------
# 参考字体发现
# ---------------------------------------------------------------------------

def project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def default_reference_candidates() -> List[str]:
    root = project_root()
    cands = [os.path.join(root, "fonts", BUNDLED_FONT_NAME)]
    for name in _WIN_FONT_CANDIDATES:
        cands.append(os.path.join(_WIN_FONTS, name))
    return cands


def find_reference_font(explicit: Optional[str] = None) -> str:
    """按优先级找一款可用的参考字体。"""
    if explicit:
        if os.path.exists(explicit):
            return explicit
        raise FileNotFoundError("配置里指定的参考字体不存在: %s" % explicit)
    for path in default_reference_candidates():
        if os.path.exists(path):
            return path
    raise FileNotFoundError(
        "找不到参考字体。请运行 `python tools/fetch_reference_font.py` 下载思源黑体，"
        "或在 config.json 的 font.reference_font 里指定一个字体文件路径。"
    )


# ---------------------------------------------------------------------------
# 解码器
# ---------------------------------------------------------------------------

@dataclass
class DecodedChar:
    source: str          # 页面里的载体字
    char: str            # 还原出的真字
    score: float         # 与最佳候选的相似度
    margin: float = 1.0  # 与次佳候选的差距，越小越可疑
    confident: bool = True


@dataclass
class DecodedText:
    text: str
    chars: List[DecodedChar] = field(default_factory=list)

    @property
    def unsure(self) -> List[DecodedChar]:
        return [c for c in self.chars if not c.confident]

    @property
    def min_score(self) -> float:
        return min((c.score for c in self.chars), default=1.0)


class PlainDecoder:
    """没有字体混淆的页面（没有 #cxSecretStyle）：原样返回文本。"""

    def __init__(self) -> None:
        self._codepoints = []
        self.font_name = "plain"

    def decode(self, text: str) -> DecodedText:
        return DecodedText(text or "", [])


class FontDecoder:
    """把一页超星里的乱码文本还原成正常文本。"""

    def __init__(self, font_data: bytes, bank: GlyphBank,
                 threshold: float = DEFAULT_THRESHOLD,
                 min_margin: float = DEFAULT_MIN_MARGIN,
                 size: int = RENDER_SIZE, grid: int = GRID,
                 font_name: str = "cxsecret"):
        self.font_data = font_data
        self.font_name = font_name
        self.bank = bank
        self.threshold = threshold
        self.min_margin = min_margin
        self.size = size
        self.grid = grid
        self._font = ImageFont.truetype(io.BytesIO(font_data), size)
        self._codepoints = read_cmap_codepoints(font_data)
        self._mapping: Dict[str, Tuple[str, float, float]] = {}

    # -- 构造 ------------------------------------------------------------
    @classmethod
    def from_css(cls, css_text: str, bank: GlyphBank, **kwargs) -> "FontDecoder":
        match = _FONT_DATA_RE.search(css_text)
        if not match:
            raise ValueError("页面样式里没有找到内嵌字体(超星可能改版了)")
        b64 = _B64_RE.search(match.group(1))
        if not b64:
            raise ValueError("内嵌字体不是 base64 编码")
        data = base64.b64decode(re.sub(r"\s+", "", b64.group(1)))
        return cls(data, bank, **kwargs)

    @classmethod
    def from_style_element(cls, style_html: str, bank: GlyphBank, **kwargs) -> "FontDecoder":
        return cls.from_css(style_html, bank, **kwargs)

    # -- 查询 ------------------------------------------------------------
    def is_encrypted(self, ch: str) -> bool:
        """该字符是否属于这套字体的载体字。"""
        return ord(ch) in self._codepoints

    def decode_char(self, ch: str) -> Optional[Tuple[str, float, float]]:
        """返回 (真字, 相似度, 与次佳候选的差距)；非载体字返回 None。"""
        if not self.is_encrypted(ch):
            return None
        cached = self._mapping.get(ch)
        if cached is not None:
            return cached
        vec = render_glyph(self._font, ch, self.size, self.grid)
        if vec is None:
            return None
        top = self.bank.top_k(vec, k=2)
        if not top:
            return None
        best, score = top[0]
        margin = score - (top[1][1] if len(top) > 1 else 0.0)
        result = (best, score, margin)
        self._mapping[ch] = result
        return result

    def decode(self, text: str) -> DecodedText:
        out: List[str] = []
        chars: List[DecodedChar] = []
        for ch in text or "":
            hit = self.decode_char(ch)
            if hit is None:
                out.append(ch)
                continue
            real, score, margin = hit
            out.append(real)
            confident = score >= self.threshold and margin >= self.min_margin
            chars.append(DecodedChar(ch, real, score, margin, confident))
        return DecodedText("".join(out), chars)

    # -- 批量 ------------------------------------------------------------
    def warm_up(self, text: str) -> None:
        for ch in set(text or ""):
            self.decode_char(ch)


def make_decoder(style_html: str, reference_font: Optional[str] = None,
                 cache_dir: Optional[str] = None,
                 charset: str = "common",
                 threshold: float = DEFAULT_THRESHOLD,
                 min_margin: float = DEFAULT_MIN_MARGIN) -> FontDecoder:
    """一次性构造 decoder：找参考字体 -> 准备字形库(带缓存) -> 解析页面字体。"""
    path = find_reference_font(reference_font)
    bank = GlyphBank(path, charset=charset, cache_dir=cache_dir).ensure()
    return FontDecoder.from_css(style_html, bank, threshold=threshold, min_margin=min_margin)
