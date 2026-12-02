# -*- coding: utf-8 -*-
"""视频任务点控制：静音 + 倍速 + 自动播放 + 播完自动下一节。

超星的视频在 ``ananas/modules/video`` 这个 iframe 里，里面就是一个普通
``<video>`` 元素，所以直接改属性就能控制，不需要模拟点击播放器。
"""
from __future__ import annotations

import time
from typing import Dict, Optional

#: 视频播放器的 iframe 地址特征
VIDEO_FRAME_HINTS = ("modules/video", "ananas/modules/video")
#: 默认倍速
DEFAULT_RATE = 1.5

_STATE_JS = r"""
var v = document.querySelector('video');
if (!v) { return {found: false}; }
return {found: true, duration: v.duration || 0, current: v.currentTime || 0,
        paused: !!v.paused, muted: !!v.muted, rate: v.playbackRate || 1,
        ended: !!v.ended};
"""

_CONFIGURE_JS = r"""
var v = document.querySelector('video');
if (!v) { return {ok: false}; }
try { v.muted = %s; } catch (e) {}
try { v.playbackRate = %s; } catch (e) {}
try { v.play(); } catch (e) {}
return {ok: true, muted: !!v.muted, rate: v.playbackRate, paused: !!v.paused};
"""

_PAUSE_JS = r"""
var v = document.querySelector('video');
if (!v) { return false; }
try { %s } catch (e) { return false; }
return true;
"""

#: 章节页右下角的「下一节」按钮（id 固定），没有就按文字找
_NEXT_JS = r"""
var el = document.getElementById('prevNextFocusNext');
if (el) { el.click(); return true; }
var nodes = document.querySelectorAll('a,div,span');
for (var i = 0; i < nodes.length; i++) {
  var t = (nodes[i].innerText || '').trim();
  if (t === '下一节' || t === '下一章') { nodes[i].click(); return true; }
}
return false;
"""


def find_video_frame(session, timeout: float = 15.0):
    """找到播放视频的那个 frame；没有就返回 None。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            frames = list(session.page.get_frames())
        except Exception:
            frames = []
        for fr in frames:
            url = fr.url or ""
            if any(hint in url for hint in VIDEO_FRAME_HINTS):
                return fr
        for fr in frames:
            try:
                if fr.run_js("return !!document.querySelector('video')"):
                    return fr
            except Exception:
                continue
        try:
            if session.page.run_js("return !!document.querySelector('video')"):
                return session.page
        except Exception:
            pass
        time.sleep(0.5)
    return None


def state(frame) -> Dict:
    """当前视频状态：found/duration/current/paused/muted/rate/ended。"""
    try:
        return frame.run_js(_STATE_JS) or {"found": False}
    except Exception:
        return {"found": False}


def configure(frame, rate: float = DEFAULT_RATE, mute: bool = True) -> Dict:
    """静音、设倍速、开始播放。"""
    script = _CONFIGURE_JS % ("true" if mute else "false", float(rate))
    try:
        return frame.run_js(script) or {"ok": False}
    except Exception:
        return {"ok": False}


def set_paused(frame, paused: bool) -> bool:
    try:
        return bool(frame.run_js(_PAUSE_JS % ("v.pause();" if paused else "v.play();")))
    except Exception:
        return False


def next_chapter(session) -> bool:
    """点「下一节」，自动切到下一个任务点/章节。"""
    try:
        return bool(session.page.run_js(_NEXT_JS))
    except Exception:
        return False
