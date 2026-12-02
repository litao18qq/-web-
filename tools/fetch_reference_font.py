# -*- coding: utf-8 -*-
"""下载超星的参考字体（思源黑体 SC Normal）。

超星的 cxSecretStyle 字体是 Source Han Sans CN Normal 的子集，字形经过重采样，
所以必须用同款字体做参考才能稳定还原。仓库的 fonts/ 目录里已经带了一份，
只有在文件被删掉、或者想换镜像时才需要跑这个脚本。

用法::

    python tools/fetch_reference_font.py
    python tools/fetch_reference_font.py --url https://example.com/xxx.otf
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from chaoxing.font import BUNDLED_FONT_NAME, read_cmap_codepoints  # noqa: E402

MIRRORS = [
    "https://fastly.jsdelivr.net/gh/adobe-fonts/source-han-sans@2.004R/OTF/SimplifiedChinese/SourceHanSansSC-Normal.otf",
    "https://cdn.jsdelivr.net/gh/adobe-fonts/source-han-sans@2.004R/OTF/SimplifiedChinese/SourceHanSansSC-Normal.otf",
]


def download(url: str) -> bytes:
    print("下载 %s" % url)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        data = resp.read()
    if len(data) < 1024 * 1024:
        raise RuntimeError("下载内容太小(%d 字节)，可能不是字体" % len(data))
    # 校验一下确实是可用字体
    codepoints = read_cmap_codepoints(data)
    if 0x4E00 not in codepoints:
        raise RuntimeError("下载到的文件不是含中文的字体")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description="下载参考字体")
    parser.add_argument("--url", default="", help="自定义下载地址")
    parser.add_argument("--out", default=os.path.join(ROOT, "fonts", BUNDLED_FONT_NAME))
    args = parser.parse_args()

    urls = [args.url] if args.url else list(MIRRORS)
    last_error = None
    for url in urls:
        try:
            data = download(url)
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            print("失败: %s" % exc)
            continue
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with tempfile.NamedTemporaryFile(delete=False, dir=os.path.dirname(os.path.abspath(args.out))) as fh:
            fh.write(data)
            tmp = fh.name
        os.replace(tmp, args.out)
        print("已保存到 %s (%.1f MB)" % (args.out, len(data) / 1024.0 / 1024.0))
        return 0
    print("全部镜像都失败了: %s" % last_error)
    print("可以手动下载字体后放到 %s" % args.out)
    return 1


if __name__ == "__main__":
    sys.exit(main())
