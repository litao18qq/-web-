# -*- coding: utf-8 -*-
"""字体解码器的单元测试：用真实抓下来的超星子集字体验证还原结果。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from chaoxing.font import (GlyphBank, FontDecoder, find_reference_font,
                           read_cmap_codepoints)

SAMPLE_FONT = os.path.join(ROOT, "bbb.ttf")
CACHE_DIR = os.path.join(ROOT, ".cache")

#: 从渲染图里人工核对过的 载体字 -> 真字
KNOWN = {
    "\u4F5D": "索",  # 4F5D
    "\u6236": "指",
    "\u6272": "本",
    "\u6274": "象",
    "\u6275": "明",
    "\u6277": "是",
    "\u6278": "单",
    "\u627B": "人",
    "\u627D": "属",
    "\u6281": "性",
    "\u6287": "然",
    "\u628B": "其",
    "\u6294": "生",
    "\u62A3": "范",
    "\u62A7": "实",
}

_DECODER = None


def get_decoder():
    """整个测试模块共用一个 decoder（构建字形库比较慢）。"""
    global _DECODER
    if _DECODER is None:
        with open(SAMPLE_FONT, "rb") as fh:
            data = fh.read()
        bank = GlyphBank(find_reference_font(), cache_dir=CACHE_DIR).ensure()
        _DECODER = FontDecoder(data, bank)
    return _DECODER


class TestCmap(unittest.TestCase):
    def test_cmap_has_carriers(self):
        with open(SAMPLE_FONT, "rb") as fh:
            data = fh.read()
        codepoints = read_cmap_codepoints(data)
        self.assertEqual(len(codepoints), 99)
        self.assertIn(0x4F5D, codepoints)


class TestDecode(unittest.TestCase):
    def test_known_pairs(self):
        decoder = get_decoder()
        for carrier, real in KNOWN.items():
            hit = decoder.decode_char(carrier)
            self.assertIsNotNone(hit, "载体字 %r 没有解码结果" % carrier)
            self.assertEqual(hit[0], real, "载体字 %r 解码错误" % carrier)

    def test_decode_all_carriers_confident(self):
        decoder = get_decoder()
        text = "".join(sorted(KNOWN))
        decoded = decoder.decode(text)
        self.assertEqual(decoded.text, "".join(KNOWN[c] for c in sorted(KNOWN)))
        self.assertEqual(decoded.unsure, [])
        self.assertGreater(decoded.min_score, 0.90)

    def test_plain_text_passthrough(self):
        decoder = get_decoder()
        plain = "第1题 【单选题】 A. 选项"
        self.assertEqual(decoder.decode(plain).text, plain)
        self.assertFalse(decoder.is_encrypted("A"))

    def test_full_sample_font(self):
        """把 bbb.ttf 里的 99 个载体字全部解一遍，确认都落在合理的汉字/符号上。"""
        decoder = get_decoder()
        carriers = "".join(chr(cp) for cp in sorted(read_cmap_codepoints(decoder.font_data)))
        decoded = decoder.decode(carriers)
        self.assertEqual(len(decoded.text), len(carriers))
        self.assertLessEqual(len(decoded.unsure), 2, "低置信度字符过多: %s" % decoded.unsure)
        # 还原结果里不应该再出现原来的载体字
        for ch in decoded.text:
            self.assertNotIn(ch, carriers, "还原后仍含载体字 %r" % ch)


if __name__ == "__main__":
    unittest.main(verbosity=2)
