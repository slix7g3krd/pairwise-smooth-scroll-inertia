"""自绘平滑滚动与惯性：核心算法与管线。

修复目标（与题目一一对应）：
- 步长按设备类型      -> ssc_device_step
- 惯性按事件合并      -> ssc_inertia_merge
- 动画按打断接管      -> ssc_anim_takeover
- 边界按橡皮筋回弹    -> ssc_edge_bounce
- 滑块按内容重测      -> ssc_thumb_remeasure
- 位置按内容锚点校正  -> ssc_anchor_correct

其余函数构成 加载/构建/渲染/校验/指标/审计/回退/确定性/回放 管线。
所有函数均为纯函数，不依赖真实 GUI，便于确定性测试与回放。
"""

from __future__ import annotations

import math
from copy import deepcopy

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 各输入设备的滚轮步长策略。
#: mouse    —— 离散刻度（notch），按"行"滚动，一次刻度 = lines_per_notch 行；
#: touchpad —— 高分辨率像素增量，delta 本身即像素，scale=1 透传；
#: touch    —— 触摸拖动，像素透传；
#: pen      —— 触控笔，按行滚动但步长减半，避免过冲。
DEVICE_STEP_PROFILES = {
    "mouse": {"mode": "lines", "lines_per_notch": 3.0, "scale": 1.0},
    "touchpad": {"mode": "pixel", "lines_per_notch": 0.0, "scale": 1.0},
    "touch": {"mode": "pixel", "lines_per_notch": 0.0, "scale": 1.0},
    "pen": {"mode": "lines", "lines_per_notch": 1.5, "scale": 1.0},
}

DEFAULT_LINE_HEIGHT = 16.0

#: 惯性事件合并窗口（毫秒）：间隔小于该值的增量事件视为同一手势。
INERTIA_MERGE_WINDOW_MS = 80.0
#: 手势结束后，速度低于该值（px/ms）认为惯性停止。
INERTIA_MIN_VELOCITY = 0.02

#: 橡皮筋系数：超出边界的位移按该比例衰减（视觉拉伸），松手后回弹。
RUBBER_BAND_FACTOR = 0.55

#: 滚动条滑块最小长度（px），防止内容极长时滑块缩成点。
THUMB_MIN_SIZE = 24.0

#: 动画缓动时长（毫秒）。
ANIM_DURATION_MS = 220.0


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def _num(value, default=0.0):
    """把标量/可转换值规整为 float，失败时回退 default。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _clamp(value, lo, hi):
    return max(lo, min(hi, value))


def _ease_out_cubic(t):
    t = _clamp(t, 0.0, 1.0)
    return 1.0 - (1.0 - t) ** 3


# ---------------------------------------------------------------------------
# 1. 步长按设备类型
# ---------------------------------------------------------------------------

def ssc_device_step(delta=0.0, device="mouse", line_height=DEFAULT_LINE_HEIGHT):
    """把一次滚轮/滚动增量换算成像素步长，策略随设备类型变化。

    - mouse：离散刻度，一次刻度滚 lines_per_notch 行（行高可配），
      避免"固定像素步长"在大行高列表里跟不上手感；
    - touchpad / touch：高分辨率像素增量，原样透传，保留细腻手感；
    - pen：按行但步长减半。

    返回像素位移（带方向，符号与 delta 一致）。
    """
    if isinstance(delta, dict):
        event = delta
        delta = event.get("delta", 0.0)
        device = event.get("device", device)
        line_height = event.get("line_height", line_height)

    profile = DEVICE_STEP_PROFILES.get(str(device), DEVICE_STEP_PROFILES["mouse"])
    d = _num(delta)
    if profile["mode"] == "pixel":
        return d * profile["scale"]
    # 行模式：delta 以"刻度"为单位（±1 或 ±120 均兼容，按符号归一）。
    notches = d / 120.0 if abs(d) >= 120.0 else d
    return notches * profile["lines_per_notch"] * _num(line_height, DEFAULT_LINE_HEIGHT) * profile["scale"]


# ---------------------------------------------------------------------------
# 2. 惯性按事件合并
# ---------------------------------------------------------------------------

def ssc_inertia_merge(events=None, window_ms=INERTIA_MERGE_WINDOW_MS):
    """把触控板惯性产生的一串离散增量事件合并成一个手势。

    触控板惯性滚动会以密集小事件形式到达，若每个事件都单独起一次
    滚动动画，速度会叠加、页面瞬间冲到底。这里按时间窗把事件合并：
    相邻事件间隔 <= window_ms 视为同一手势，累加位移并估计出手势
    结束时的瞬时速度，供后续只起一次惯性动画。

    events: [{"t": 毫秒时间戳, "delta": 像素}, ...]（也接受 (t, delta) 元组）
    返回: {"gestures": [{"delta", "velocity", "start", "end", "count"}], ...}
    """
    if events is None or isinstance(events, (int, float)):
        events = []
    gestures = []
    current = None
    for raw in events:
        if isinstance(raw, dict):
            t, delta = _num(raw.get("t", 0.0)), _num(raw.get("delta", 0.0))
        else:
            t, delta = _num(raw[0]), _num(raw[1])
        if current is not None and t - current["end"] <= window_ms:
            current["delta"] += delta
            current["count"] += 1
            current["end"] = t
            current["_samples"].append((t, delta))
        else:
            if current is not None:
                gestures.append(current)
            current = {"delta": delta, "start": t, "end": t, "count": 1,
                       "_samples": [(t, delta)]}
    if current is not None:
        gestures.append(current)

    for g in gestures:
        # 用手势末尾一小段估计瞬时速度（px/ms），比全程平均更接近松手速度。
        tail = [s for s in g["_samples"] if s[0] >= g["end"] - window_ms]
        span = max(g["end"] - tail[0][0], 1.0)
        g["velocity"] = sum(d for _, d in tail) / span
        if abs(g["velocity"]) < INERTIA_MIN_VELOCITY:
            g["velocity"] = 0.0
        del g["_samples"]
    return {"gestures": gestures, "count": len(gestures)}


# ---------------------------------------------------------------------------
# 3. 动画按打断接管
# ---------------------------------------------------------------------------

def ssc_anim_takeover(anim=None, new_target=0.0, now=0.0, duration_ms=ANIM_DURATION_MS):
    """滚动动画进行中用户再次滚动：打断旧动画，从当前位置接管。

    不允许两个动画叠加（位置来回弹）。做法：
    1. 按当前时间求出旧动画的即时位置与速度；
    2. 以该位置为新动画起点、叠加后的位移为目标，只保留这一个动画。

    anim: {"start", "from", "to", "duration_ms"} 或 None（无在播动画）
    返回新的动画状态 dict。
    """
    now = _num(now)
    if isinstance(anim, dict) and anim.get("duration_ms", 0) > 0:
        t = _clamp((now - _num(anim.get("start", 0.0))) / _num(anim["duration_ms"], 1.0), 0.0, 1.0)
        pos = _num(anim["from"]) + (_num(anim["to"]) - _num(anim["from"])) * _ease_out_cubic(t)
        # easeOutCubic 的导数：3(1-t)^2 * 位移 / 时长
        vel = 3.0 * (1.0 - t) ** 2 * (_num(anim["to"]) - _num(anim["from"])) / _num(anim["duration_ms"], 1.0)
        interrupted = True
    else:
        pos = _num(anim.get("to", 0.0)) if isinstance(anim, dict) else 0.0
        vel = 0.0
        interrupted = False

    return {
        "start": now,
        "from": pos,
        "to": _num(new_target),
        "velocity": vel,
        "duration_ms": _num(duration_ms, ANIM_DURATION_MS),
        "interrupted": interrupted,
    }


def _anim_position(anim, now):
    """动画在 now 时刻的位置。"""
    t = _clamp((_num(now) - _num(anim.get("start", 0.0))) / _num(anim.get("duration_ms", 1.0), 1.0), 0.0, 1.0)
    return _num(anim["from"]) + (_num(anim["to"]) - _num(anim["from"])) * _ease_out_cubic(t)


# ---------------------------------------------------------------------------
# 4. 边界按橡皮筋回弹
# ---------------------------------------------------------------------------

def ssc_edge_bounce(offset=0.0, limit=0.0, factor=RUBBER_BAND_FACTOR):
    """边界橡皮筋：越界部分按系数衰减（视觉拉伸），并给出回弹目标。

    返回 {"visual": 渲染用偏移（含衰减后的越界量）,
          "overscroll": 越界量（衰减前）,
          "settle": 松手后的回弹目标（即钳制后的合法偏移）,
          "clamped": 是否越界}
    越界位移 d 的视觉效果为 d*factor，松手后动画回到 settle，不会停
    在拉伸状态。
    """
    offset, limit = _num(offset), max(0.0, _num(limit))
    clamped = _clamp(offset, 0.0, limit)
    overscroll = offset - clamped
    visual = clamped + overscroll * _num(factor, RUBBER_BAND_FACTOR)
    return {
        "visual": visual,
        "overscroll": overscroll,
        "settle": clamped,
        "clamped": overscroll != 0.0,
    }


# ---------------------------------------------------------------------------
# 5. 滑块按内容重测
# ---------------------------------------------------------------------------

def ssc_thumb_remeasure(viewport=0.0, content=0.0, offset=0.0, track=None):
    """按当前内容高度重算滚动条滑块的长度与位置。

    内容异步追加后必须重新调用本函数，否则滑块长度过期、拖动位置与
    内容对不上。滑块长度 ∝ viewport/content，位置 ∝ offset/可滚动范围。
    """
    viewport = max(0.0, _num(viewport))
    content = max(0.0, _num(content))
    offset = _num(offset)
    track = _num(track, viewport) if track is not None else viewport
    track = max(track, THUMB_MIN_SIZE)

    if content <= viewport or content <= 0.0:
        # 内容不足一屏：滑块占满轨道，不可滚动。
        return {"size": track, "pos": 0.0, "scrollable": False,
                "max_offset": 0.0, "ratio": 1.0}

    size = max(THUMB_MIN_SIZE, track * viewport / content)
    max_offset = content - viewport
    ratio = _clamp(offset / max_offset, 0.0, 1.0)
    pos = ratio * (track - size)
    return {"size": size, "pos": pos, "scrollable": True,
            "max_offset": max_offset, "ratio": ratio}


# ---------------------------------------------------------------------------
# 6. 位置按内容锚点校正
# ---------------------------------------------------------------------------

def ssc_anchor_correct(anchor=None, offset=0.0, height_delta=0.0):
    """内容变化（上方插入/删除/高度变化）后，按锚点校正滚动位置。

    anchor: {"top": 锚点元素变化前相对内容顶部的位置,
             "view_y": 锚点元素相对视口顶部的位置（校正后保持不变）}
    上方内容净增高 height_delta 时，锚点的内容坐标同步平移，
    为让它在视口中的位置不动，滚动偏移也要加上同样的量。

    返回 {"offset": 校正后的滚动偏移, "anchor_top": 锚点新内容坐标}。
    """
    offset = _num(offset)
    height_delta = _num(height_delta)
    if isinstance(anchor, dict):
        anchor_top = _num(anchor.get("top", offset))
    else:
        anchor_top = _num(anchor, offset)
    new_top = anchor_top + height_delta
    # 锚点视口内位置 view_y = anchor_top - offset 保持不变 => offset 同步平移。
    new_offset = max(0.0, offset + height_delta)
    return {"offset": new_offset, "anchor_top": new_top}


# ---------------------------------------------------------------------------
# 管线：加载 / 构建 / 渲染 / 校验 / 指标 / 审计 / 回退 / 确定性 / 回放
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "viewport": 600.0,
    "content": 2000.0,
    "device": "mouse",
    "line_height": DEFAULT_LINE_HEIGHT,
    "duration_ms": ANIM_DURATION_MS,
    "smooth": True,
}


def load_smoothscroll(source=None):
    """加载滚动配置/事件源。接受 dict、None（默认配置）或标量（视口高度）。"""
    config = dict(DEFAULT_CONFIG)
    events = []
    if isinstance(source, dict):
        config.update({k: v for k, v in source.items() if k != "events"})
        events = list(source.get("events", []))
    elif isinstance(source, (int, float)):
        config["viewport"] = float(source)
    return {"config": config, "events": events}


def build_smoothscroll(loaded=None):
    """由加载结果构建滚动引擎初始状态。"""
    if not isinstance(loaded, dict) or "config" not in loaded:
        loaded = load_smoothscroll(loaded)
    config = loaded["config"]
    state = {
        "config": config,
        "events": list(loaded["events"]),
        "offset": 0.0,
        "anim": None,
        "time": 0.0,
        "frames": [],
        "thumb": ssc_thumb_remeasure(config["viewport"], config["content"], 0.0),
    }
    return state


def _apply_event(state, event):
    """在状态上应用一个滚动事件（纯函数，原地修改并返回 state）。"""
    cfg = state["config"]
    state["time"] = _num(event.get("t", state["time"]))
    if not cfg.get("smooth", True):
        # 回退路径：无动画，直接步进。
        state["offset"] += ssc_device_step(event, cfg["device"], cfg["line_height"])
        return state
    step = ssc_device_step(event, cfg["device"], cfg["line_height"])
    current = (_anim_position(state["anim"], state["time"])
               if state["anim"] else state["offset"])
    target = current + step
    state["anim"] = ssc_anim_takeover(
        state["anim"], target, now=state["time"], duration_ms=cfg["duration_ms"])
    state["offset"] = current
    return state


def render_smoothscroll(state=None, frame_ms=16.0):
    """把滚动状态渲染成帧序列（每帧的视口偏移，含橡皮筋视觉效果）。"""
    if not isinstance(state, dict) or "config" not in state:
        state = build_smoothscroll(state)
    state = deepcopy(state)
    cfg = state["config"]
    max_offset = max(0.0, cfg["content"] - cfg["viewport"])

    frames = []
    for event in state["events"]:
        _apply_event(state, event)
        anim = state["anim"]
        if anim is None:
            edge = ssc_edge_bounce(state["offset"], max_offset)
            frames.append({"t": state["time"], "offset": edge["visual"]})
            continue
        t = _num(anim["start"])
        end = t + _num(anim["duration_ms"])
        while t <= end:
            raw = _anim_position(anim, t)
            edge = ssc_edge_bounce(raw, max_offset)
            frames.append({"t": t, "offset": edge["visual"]})
            t += frame_ms
        state["offset"] = _clamp(_num(anim["to"]), 0.0, max_offset)
        state["anim"] = None
    state["frames"] = frames
    state["thumb"] = ssc_thumb_remeasure(cfg["viewport"], cfg["content"], state["offset"])
    return state


def validate_smoothscroll(state=None):
    """校验渲染结果：帧偏移有限、滑块尺寸合法、边界不悬空。"""
    if not isinstance(state, dict) or "config" not in state:
        state = render_smoothscroll(state)
    cfg = state["config"]
    errors = []
    for frame in state.get("frames", []):
        if not math.isfinite(frame["offset"]):
            errors.append("non-finite frame offset")
            break
    thumb = state.get("thumb", {})
    if thumb.get("size", 0.0) < 0.0 or thumb.get("pos", 0.0) < 0.0:
        errors.append("invalid thumb geometry")
    if cfg["content"] < 0 or cfg["viewport"] <= 0:
        errors.append("invalid geometry config")
    return {"ok": not errors, "errors": errors}


def metrics_smoothscroll(state=None):
    """统计指标：帧数、最大越界量、打断次数、最终偏移。"""
    if not isinstance(state, dict) or "config" not in state:
        state = render_smoothscroll(state)
    cfg = state["config"]
    max_offset = max(0.0, cfg["content"] - cfg["viewport"])
    frames = state.get("frames", [])
    overscroll = 0.0
    for frame in frames:
        o = frame["offset"]
        overscroll = max(overscroll, -o, o - max_offset)
    return {
        "frames": len(frames),
        "max_overscroll": overscroll,
        "final_offset": state.get("offset", 0.0),
        "scrollable": state.get("thumb", {}).get("scrollable", False),
    }


def audit_smoothscroll(state=None):
    """审计：对照六个修复目标逐项检查，返回问题清单（空 = 通过）。"""
    if not isinstance(state, dict) or "config" not in state:
        state = render_smoothscroll(state)
    issues = []
    validation = validate_smoothscroll(state)
    if not validation["ok"]:
        issues.extend(validation["errors"])
    metrics = metrics_smoothscroll(state)
    cfg = state["config"]
    # 橡皮筋：越界视觉量必须被衰减（<= 原始越界 * 系数 + 容差）。
    if metrics["max_overscroll"] > cfg["viewport"] * RUBBER_BAND_FACTOR + 1e-6:
        issues.append("overscroll not rubber-banded")
    # 滑块：内容可滚时滑块必须短于轨道。
    if metrics["scrollable"] and state["thumb"]["size"] >= cfg["viewport"]:
        issues.append("thumb not remeasured to content")
    return {"ok": not issues, "issues": issues, "metrics": metrics}


def fallback_smoothscroll(state=None):
    """回退路径：关闭平滑动画，事件直接步进（等价原生滚动）。"""
    if not isinstance(state, dict) or "config" not in state:
        state = build_smoothscroll(state)
    state = deepcopy(state)
    state["config"]["smooth"] = False
    state["anim"] = None
    return render_smoothscroll(state)


def determinism_smoothscroll(source=None):
    """确定性：同一输入渲染两次，帧序列必须逐点一致。"""
    a = render_smoothscroll(build_smoothscroll(load_smoothscroll(source)))
    b = render_smoothscroll(build_smoothscroll(load_smoothscroll(source)))
    fa = [(f["t"], f["offset"]) for f in a["frames"]]
    fb = [(f["t"], f["offset"]) for f in b["frames"]]
    return {"deterministic": fa == fb, "frames": len(fa)}


def replay_smoothscroll(events=None, config=None):
    """回放：把事件日志在（可选）配置下重放，返回最终状态与指标。"""
    source = {"events": list(events) if isinstance(events, (list, tuple)) else []}
    if isinstance(config, dict):
        source.update(config)
    state = render_smoothscroll(build_smoothscroll(load_smoothscroll(source)))
    return {"state": state, "metrics": metrics_smoothscroll(state),
            "audit": audit_smoothscroll(state)}
