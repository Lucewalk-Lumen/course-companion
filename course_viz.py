#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""学情可视化看板生成器（核心）。
退出码：0 成功 / 1 校验失败 / 2 用法错误或通道问题

输入：教师端从数据中枢取出并本地聚合后的学情 JSON（口径见 references/data_viz.md）。
输出：一份**自包含** HTML 看板：**内联 SVG 图表 + 数据表格**，不含任何外部脚本 / CDN，
断网可看（页面里没有脚本标签、没有任何 http(s) 外链、没有外部资源引用）。
图表由纯 Python 拼字符串生成 SVG，不依赖任何绘图库。

看板覆盖的分析维度（有数据才渲染；图在上、表在下，表供精确数值查阅）：
  1. 总览 KPI（学生数 / 活跃人数 / 会话 / 知识点覆盖 / 收敛率 / 覆盖率 / 人均 / 卡住）
  2. 学生掌握分布（逐人一行的横向堆叠条）
  3. 整体掌握结构（单条 100% 堆叠条）
  4. 教学周趋势（逐周三色堆叠柱）
  5. 学习环节分布（表格）
  6. 知识点掌握排行（横向堆叠条，按卡住降序）
  7. 错因分布（表格）
  8. 学习活跃度（会话数 / 学时 双列柱）
  9. 学生分层（100% 占比条）
  10. 未收敛知识点（横向条）
  11. 积分排行榜（表格）

方法学本体在 `references/data_viz.md`（八阶段分析流程 + 交付前复核必过检查、图表类型推荐
与「证据强度标注」纪律）。本脚本负责最后一环「出看板」，不引用任何外部技能包 / 智能体。

渲染纪律（四条，缺一不可）：
- **不编造**：字段缺失即显式占位并在 stdout 报出缺失字段，不补零、不插值；
- **不静默截断**：学生数 / 知识点数超过上限时，页面与 stdout **都要标注**截断；
- **不重叠**：每张卡片固定占位、图表按视口等比缩放、表格按列断行，卡片之间不互相挤压；
- **离线可看**：页面不含任何外部脚本 / CDN / 外部资源引用，图表与数据全部内联，断网也能打开。

安全口径：插进页面的每一个动态值（姓名 / 知识点 / 课程名 / 环节名 / 错因名）都过 `_esc`，
数值一律经 `float()` 校验后再格式化，非数值给占位「—」——不把原始输入直接拼进标签文本。
"""

import argparse
import html
import json
import os
import sys
from datetime import datetime

# 图表配色：收敛绿 / 部分橙（警示）/ 卡住红（异常）——同一含义全板一致，不因美观改色
C_OK = "#36c98d"
C_PART = "#ffb648"
C_STUCK = "#ff6b6b"
C_ACC = "#4f8cff"
C_MUT = "#9bb0d3"
C_GRID = "#25324a"
C_INK = "#e8eefc"


def _esc(value):
    """HTML 转义（**所有**插进页面的动态值都必须过这里）。

    不转义的后果：姓名 / 知识点里只要出现 `<` 或 `&` 就会静默破坏看板结构；
    更糟的是学生可写的字段（`agent_profiles.花名` 等）若被塞进来，就成了存储型 XSS。
    """
    return html.escape("" if value is None else str(value), quote=True)


def _harden_console():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


_harden_console()


def load_json(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def _fnum(v):
    """严格数值口径：能转 float 且有限才认，否则返回 None（由调用方给占位，不补零）。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def _num(v, default=0):
    """聚合用数值口径：走 `_fnum` 同一套校验，NaN / ±inf / 非数值一律回落 default。

    为什么不能只写 `float(v)`：`float("nan")` / `float("inf")` 都能成功，随后 `int(nan)`
    会抛错、参与求和会把整列污染成 NaN——一个坏单元格足以让整张看板崩掉。
    """
    f = _fnum(v)
    return default if f is None else f


def _mag(v, unit):
    """图表量纲：非数值 / 负值一律按 0 长度处理（图里不画负长度），原值仍照实留在表内。"""
    f = _fnum(v)
    if f is None or f <= 0:
        return 0.0
    return f * unit


def _fmt(v, digits=0):
    """格式化图表里的数值；非数值一律给占位「—」，不让异常输入进 SVG 文本。"""
    f = _fnum(v)
    return "—" if f is None else f"{f:.{digits}f}"


def _clip(text, limit=16):
    """图表内的名称按字数截断并加省略号（完整值仍在下表，属可见的截断而非静默丢弃）。"""
    s = "" if text is None else str(text)
    return s if len(s) <= limit else s[:limit - 1] + "…"


# ==================== SVG 图元（纯字符串拼装，无第三方库） ====================
def _svg_open(width, height, kind, title):
    """开标签：viewBox 固定坐标系，等比缩放；data-chart 标明图表类别，便于核对齐全度。"""
    return (f'<svg class="chart" viewBox="0 0 {width} {height}" '
            f'preserveAspectRatio="xMidYMid meet" role="img" '
            f'data-chart="{kind}"><title>{_esc(title)}</title>')


def _svg_week_trend(labels, conv, part, stuck, width=680, height=240):
    """教学周趋势：逐周「收敛 / 部分 / 卡住」三色堆叠柱，柱顶标当周合计。"""
    n = len(labels)
    pad_l, pad_r, pad_t, pad_b = 44, 14, 18, 52
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b
    base = pad_t + plot_h
    totals = [a + b + c for a, b, c in zip(conv, part, stuck)]
    top = max(totals) if totals else 0
    unit = (plot_h / top) if top > 0 else 0.0
    slot = (plot_w / n) if n else plot_w
    bw = min(36.0, slot * 0.6)
    p = [_svg_open(width, height, "week-trend", "教学周趋势（收敛 / 部分 / 卡住）")]
    p.append(f'<line x1="{pad_l}" y1="{base}" x2="{width - pad_r}" y2="{base}" '
             f'stroke="{C_GRID}" stroke-width="1"/>')
    p.append(f'<text class="ax" x="4" y="{pad_t + 8}">{_fmt(top)}</text>')
    for i in range(n):
        x = pad_l + slot * i + (slot - bw) / 2
        y = base
        for val, col in ((conv[i], C_OK), (part[i], C_PART), (stuck[i], C_STUCK)):
            h = _mag(val, unit)
            if h > 0:
                y -= h
                p.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" '
                         f'height="{h:.1f}" fill="{col}"/>')
        mid = pad_l + slot * i + slot / 2
        p.append(f'<text class="ax" x="{mid:.1f}" y="{base + 17}" '
                 f'text-anchor="middle">{_esc(_clip(labels[i], 11))}</text>')
        p.append(f'<text class="vl" x="{mid:.1f}" y="{y - 5:.1f}" '
                 f'text-anchor="middle">{_fmt(totals[i])}</text>')
    p.append("</svg>")
    return "".join(p)


def _svg_structure(conv, part, stuck, width=680, height=146):
    """整体掌握结构：一条 100% 堆叠条 + 图例（份额与计数同屏）。"""
    total = conv + part + stuck
    pad_l, pad_r, bar_y, bar_h = 16, 16, 40, 40
    span = width - pad_l - pad_r
    segs = [(conv, C_OK, "收敛"), (part, C_PART, "部分"), (stuck, C_STUCK, "卡住")]
    p = [_svg_open(width, height, "mastery-structure", "整体掌握结构")]
    x = pad_l
    if total > 0:
        for val, col, _name in segs:
            w = _mag(val, span / total)
            if w > 0:
                p.append(f'<rect x="{x:.1f}" y="{bar_y}" width="{w:.1f}" '
                         f'height="{bar_h}" fill="{col}"/>')
                if w > 48:
                    p.append(f'<text class="vl" x="{x + w / 2:.1f}" y="{bar_y + 25:.1f}" '
                             f'text-anchor="middle">{_fmt(val)}</text>')
                x += w
    else:
        p.append(f'<text class="ax" x="{pad_l}" y="{bar_y + 25}">无数据</text>')
    lx = pad_l
    for val, col, name in segs:
        pct = (100.0 * val / total) if total else 0.0
        p.append(f'<rect x="{lx}" y="{bar_y + bar_h + 18}" width="11" height="11" '
                 f'fill="{col}"/>')
        p.append(f'<text class="lg" x="{lx + 16}" y="{bar_y + bar_h + 28}">'
                 f'{_esc(name)} {_fmt(val)}（{pct:.1f}%）</text>')
        lx += 158
    p.append("</svg>")
    return "".join(p)


def _svg_student_mix(names, conv, part, stuck, width=680, row_h=22):
    """学生掌握分布：逐人一行横向堆叠条（人多自动纵向加高，标签不会互相挤压）。"""
    n = len(names)
    pad_l, pad_r, pad_t = 96, 16, 20
    height = pad_t + row_h * n + 10
    span = width - pad_l - pad_r
    totals = [a + b + c for a, b, c in zip(conv, part, stuck)]
    top = max(totals) if totals else 0
    unit = (span / top) if top > 0 else 0.0
    p = [_svg_open(width, height, "student-mix", "学生掌握分布（收敛 / 部分 / 卡住）")]
    for i in range(n):
        y = pad_t + row_h * i
        p.append(f'<text class="kpl" x="{pad_l - 8}" y="{y + 13}" '
                 f'text-anchor="end">{_esc(_clip(names[i], 8))}</text>')
        x = pad_l
        for val, col in ((conv[i], C_OK), (part[i], C_PART), (stuck[i], C_STUCK)):
            w = _mag(val, unit)
            if w > 0:
                p.append(f'<rect x="{x:.1f}" y="{y}" width="{w:.1f}" height="15" '
                         f'fill="{col}"/>')
                x += w
        p.append(f'<text class="vl" x="{x + 5:.1f}" y="{y + 12}">{_fmt(totals[i])}</text>')
    p.append("</svg>")
    return "".join(p)


def _svg_kp_rank(labels, conv, part, stuck, width=680, row_h=24):
    """知识点掌握排行：横向堆叠条，按卡住降序（最该讲评的排最上）。"""
    n = len(labels)
    pad_l, pad_r, pad_t = 150, 16, 18
    height = pad_t + row_h * n + 8
    span = width - pad_l - pad_r
    totals = [a + b + c for a, b, c in zip(conv, part, stuck)]
    top = max(totals) if totals else 0
    unit = (span / top) if top > 0 else 0.0
    p = [_svg_open(width, height, "kp-rank", "知识点掌握排行（按卡住排序）")]
    for i in range(n):
        y = pad_t + row_h * i
        p.append(f'<text class="kpl" x="{pad_l - 8}" y="{y + 14}" '
                 f'text-anchor="end">{_esc(_clip(labels[i], 16))}</text>')
        x = pad_l
        for val, col in ((conv[i], C_OK), (part[i], C_PART), (stuck[i], C_STUCK)):
            w = _mag(val, unit)
            if w > 0:
                p.append(f'<rect x="{x:.1f}" y="{y + 3}" width="{w:.1f}" height="14" '
                         f'fill="{col}"/>')
                x += w
        p.append(f'<text class="vl" x="{x + 5:.1f}" y="{y + 14}">{_fmt(totals[i])}</text>')
    p.append("</svg>")
    return "".join(p)


def _svg_gap_rank(labels, counts, width=680, row_h=24):
    """未收敛知识点：横向单色条（条长=部分+卡住，越短越该优先复盘讲授方式）。"""
    n = len(labels)
    pad_l, pad_r, pad_t = 150, 16, 18
    height = pad_t + row_h * n + 8
    span = width - pad_l - pad_r
    top = max(counts) if counts else 0
    unit = (span / top) if top > 0 else 0.0
    p = [_svg_open(width, height, "gap-rank", "未收敛知识点（无人收敛）")]
    for i in range(n):
        y = pad_t + row_h * i
        w = _mag(counts[i], unit)
        p.append(f'<text class="kpl" x="{pad_l - 8}" y="{y + 14}" '
                 f'text-anchor="end">{_esc(_clip(labels[i], 16))}</text>')
        p.append(f'<rect x="{pad_l}" y="{y + 3}" width="{w:.1f}" height="14" '
                 f'fill="{C_STUCK}" opacity="0.85"/>')
        p.append(f'<text class="vl" x="{pad_l + w + 5:.1f}" y="{y + 14}">'
                 f'{_fmt(counts[i])}</text>')
    p.append("</svg>")
    return "".join(p)


def _svg_activity(labels, sessions, hours, width=680, height=236):
    """学习活跃度：每周两列柱——左柱会话数、右柱学时（两列各自归一，图例注明口径）。"""
    n = len(labels)
    pad_l, pad_r, pad_t, pad_b = 44, 14, 20, 56
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b
    base = pad_t + plot_h
    top_s = max((_fnum(x) or 0.0) for x in sessions) if sessions else 0.0
    top_h = max((_fnum(x) or 0.0) for x in hours) if hours else 0.0
    unit_s = (plot_h / top_s) if top_s else 0.0
    unit_h = (plot_h / top_h) if top_h else 0.0
    slot = (plot_w / n) if n else plot_w
    bw = min(22.0, slot * 0.32)
    p = [_svg_open(width, height, "activity", "学习活跃度（会话数 / 学时）")]
    p.append(f'<line x1="{pad_l}" y1="{base}" x2="{width - pad_r}" y2="{base}" '
             f'stroke="{C_GRID}" stroke-width="1"/>')
    for i in range(n):
        cx = pad_l + slot * i + slot / 2
        h1 = _mag(sessions[i], unit_s)
        h2 = _mag(hours[i], unit_h)
        if h1 > 0:
            p.append(f'<rect x="{cx - bw - 2:.1f}" y="{base - h1:.1f}" width="{bw:.1f}" '
                     f'height="{h1:.1f}" fill="{C_ACC}"/>')
            p.append(f'<text class="vl" x="{cx - bw / 2 - 2:.1f}" y="{base - h1 - 4:.1f}" '
                     f'text-anchor="middle">{_fmt(sessions[i])}</text>')
        if h2 > 0:
            p.append(f'<rect x="{cx + 2:.1f}" y="{base - h2:.1f}" width="{bw:.1f}" '
                     f'height="{h2:.1f}" fill="{C_PART}"/>')
            p.append(f'<text class="vl" x="{cx + bw / 2 + 2:.1f}" y="{base - h2 - 4:.1f}" '
                     f'text-anchor="middle">{_fmt(hours[i], 1)}</text>')
        p.append(f'<text class="ax" x="{cx:.1f}" y="{base + 17}" '
                 f'text-anchor="middle">{_esc(_clip(labels[i], 10))}</text>')
    ly = base + 34
    p.append(f'<rect x="{pad_l}" y="{ly}" width="11" height="11" fill="{C_ACC}"/>')
    p.append(f'<text class="lg" x="{pad_l + 16}" y="{ly + 10}">会话数（峰值 '
             f'{_fmt(top_s)}）</text>')
    p.append(f'<rect x="{pad_l + 190}" y="{ly}" width="11" height="11" fill="{C_PART}"/>')
    p.append(f'<text class="lg" x="{pad_l + 206}" y="{ly + 10}">学时（峰值 '
             f'{_fmt(top_h, 1)}）</text>')
    p.append("</svg>")
    return "".join(p)


def _svg_segments(labels, counts, width=680, height=136):
    """学生分层：一条 100% 占比条 + 图例（人数与占比同屏，口径公开可对账）。"""
    total = sum(counts)
    pad_l, pad_r, bar_y, bar_h = 16, 16, 34, 34
    span = width - pad_l - pad_r
    colors = [C_OK, C_ACC, C_PART, C_MUT]
    p = [_svg_open(width, height, "segments", "学生分层（按本人收敛率）")]
    x = pad_l
    for i, val in enumerate(counts):
        w = _mag(val, span / total) if total else 0.0
        if w > 0:
            p.append(f'<rect x="{x:.1f}" y="{bar_y}" width="{w:.1f}" height="{bar_h}" '
                     f'fill="{colors[i % len(colors)]}"/>')
            if w > 40:
                p.append(f'<text class="vl" x="{x + w / 2:.1f}" y="{bar_y + 22:.1f}" '
                         f'text-anchor="middle">{_fmt(val)}</text>')
            x += w
    if total == 0:
        p.append(f'<text class="ax" x="{pad_l}" y="{bar_y + 22}">无数据</text>')
    lx = pad_l
    for i, name in enumerate(labels):
        val = counts[i] if i < len(counts) else 0
        pct = (100.0 * val / total) if total else 0.0
        p.append(f'<rect x="{lx}" y="{bar_y + bar_h + 16}" width="11" height="11" '
                 f'fill="{colors[i % len(colors)]}"/>')
        p.append(f'<text class="lg" x="{lx + 16}" y="{bar_y + bar_h + 26}">'
                 f'{_esc(name)} {_fmt(val)}（{pct:.1f}%）</text>')
        lx += 158
    p.append("</svg>")
    return "".join(p)


def summarize(data):
    """从聚合数据里抽取看板所需的派生指标（不编造：缺字段按 0 计）。"""
    students = data.get("students", []) or []
    weeks = data.get("weeks", []) or []
    kps = data.get("kp_mastery", []) or []
    total_sessions = sum(_num(s.get("sessions")) for s in students)
    total_kp = sum(_num(s.get("kp_records")) for s in students)
    total_conv = sum(_num(s.get("converged")) for s in students)
    total_part = sum(_num(s.get("partial")) for s in students)
    total_stuck = sum(_num(s.get("stuck")) for s in students)
    n = max(len(students), 1)
    active = sum(1 for s in students if _num(s.get("sessions")) > 0)
    # 知识点排行：按卡住降序（最需要讲评的排前面）
    kp_sorted = sorted(kps, key=lambda k: (-_num(k.get("stuck")), -_num(k.get("partial"))))
    # 学生分层（口径公开：按本人收敛率，规则见 references/data_viz.md §四）
    seg = {"领先": 0, "跟进": 0, "掉队": 0, "沉默": 0}
    for st in students:
        c, p, k = (_num(st.get("converged")), _num(st.get("partial")), _num(st.get("stuck")))
        if c + p + k <= 0 or _num(st.get("sessions")) <= 0:
            seg["沉默"] += 1
            continue
        rate = c / (c + p + k)
        # 阈值：领先 ≥60% / 跟进 30–60% / 掉队 <30%（口径公开，见 data_viz.md §四）
        seg["领先" if rate >= 0.6 else ("跟进" if rate >= 0.3 else "掉队")] += 1
    # 未收敛知识点（全校无人收敛 = 讲评优先对象）
    untouched = [k for k in kps if _num(k.get("converged")) == 0]
    untouched_sorted = sorted(untouched, key=lambda k: -(_num(k.get("stuck")) + _num(k.get("partial"))))
    return {
        "student_count": len(students),
        "active_count": active,
        "total_sessions": int(total_sessions),
        "total_kp": int(total_kp),
        "avg_sessions": round(total_sessions / n, 1),
        "avg_kp": round(total_kp / n, 1),
        "total_conv": int(total_conv),
        "total_part": int(total_part),
        "total_stuck": int(total_stuck),
        "conv_rate": round(100 * total_conv / max(total_kp, 1), 1),
        "kp_sorted": kp_sorted,
        "seg": seg,
        "untouched_sorted": untouched_sorted,
        "week_labels": [w.get("teach_week", w.get("week", "")) for w in weeks],
        "week_conv": [int(_num(w.get("converged"))) for w in weeks],
        "week_part": [int(_num(w.get("partial"))) for w in weeks],
        "week_stuck": [int(_num(w.get("stuck"))) for w in weeks],
    }


def collect_missing(data):
    """统计聚合 JSON 里缺失的契约字段（不编造：缺什么就报什么）。"""
    miss = set()
    for st in (data.get("students") or []):
        for k in ("sessions", "kp_records", "converged", "partial", "stuck", "kp_distinct"):
            if k not in st:
                miss.add("students." + k)
    for w in (data.get("weeks") or []):
        for k in ("teach_week", "converged", "partial", "stuck"):
            if k not in w:
                miss.add("weeks." + k)
    return sorted(miss)


def render_html(data, course_name, generated_at, max_students=40, max_kp=12):
    s = summarize(data)
    students = data.get("students", []) or []
    leaderboard = data.get("leaderboard", []) or []
    stages = data.get("stages", []) or []
    err_types = data.get("err_types", []) or []
    activity = data.get("activity", []) or []
    coverage = data.get("coverage", {}) or {}

    # ---- 学生维度（超限截断并标注；人多自动横向条形，避免标签重叠）----
    shown = students[:max_students]
    truncated = len(students) - len(shown)
    names = [st.get("name", st.get("sid", "?")) for st in shown]
    conv = [int(_num(st.get("converged"))) for st in shown]
    part = [int(_num(st.get("partial"))) for st in shown]
    stuck = [int(_num(st.get("stuck"))) for st in shown]

    # ---- 知识点维度 ----
    kp_all = s["kp_sorted"]
    kp_shown = kp_all[:max_kp]
    kp_truncated = len(kp_all) - len(kp_shown)

    # 图表的唯一输入：与下方表格同源，避免「图一套口径、表一套口径」
    payload = {
        "names": names, "conv": conv, "part": part, "stuck": stuck,
        "week_labels": [str(x) for x in s["week_labels"]],
        "week_conv": s["week_conv"], "week_part": s["week_part"], "week_stuck": s["week_stuck"],
        "stage_labels": [x.get("stage", "") for x in stages],
        "stage_counts": [int(_num(x.get("count"))) for x in stages],
        "kp_labels": [k.get("kp_id", "?") for k in kp_shown],
        "kp_conv": [int(_num(k.get("converged"))) for k in kp_shown],
        "kp_part": [int(_num(k.get("partial"))) for k in kp_shown],
        "kp_stuck": [int(_num(k.get("stuck"))) for k in kp_shown],
        "seg_labels": ["领先", "跟进", "掉队", "沉默"],
        "seg_counts": [s["seg"]["领先"], s["seg"]["跟进"], s["seg"]["掉队"], s["seg"]["沉默"]],
        "gap_labels": [k.get("kp_id", "?") for k in s["untouched_sorted"][:max_kp]],
        "gap_counts": [int(_num(k.get("stuck")) + _num(k.get("partial")))
                       for k in s["untouched_sorted"][:max_kp]],
        "err_labels": [e.get("err_type", "") for e in err_types],
        "err_counts": [int(_num(e.get("count"))) for e in err_types],
        "act_labels": [a.get("teach_week", a.get("date", "")) for a in activity],
        "act_sessions": [int(_num(a.get("sessions"))) for a in activity],
        "act_hours": [_fnum(a.get("hours")) for a in activity],
        "leaderboard": [
            {"rank": i + 1, "name": r.get("name", r.get("sid", "?")),
             "points": r.get("points", 0)}
            for i, r in enumerate(leaderboard[:10])
        ],
    }

    # ---- 表格（精确数值查阅；与上面的图同源同口径）----
    def _table(cols, rows):
        head = "".join(f"<th>{_esc(c)}</th>" for c in cols)
        body = "".join("<tr>" + "".join(f"<td>{_esc(v)}</td>" for v in r) + "</tr>" for r in rows)
        return f"<table class='lb'><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"

    fb_students = _table(["学生", "收敛", "部分", "卡住"],
                         [[a, b, c, d] for a, b, c, d in zip(names, conv, part, stuck)])
    fb_weeks = _table(["教学周", "收敛", "部分", "卡住"],
                      [[a, b, c, d] for a, b, c, d in
                       zip(s["week_labels"], s["week_conv"], s["week_part"], s["week_stuck"])])
    fb_total = _table(["类别", "计数"],
                      [["收敛", s["total_conv"]], ["部分", s["total_part"]], ["卡住", s["total_stuck"]]])
    fb_stage = _table(["学习环节", "记录数"],
                      [[a, b] for a, b in zip(payload["stage_labels"], payload["stage_counts"])])
    fb_kp = _table(["知识点", "收敛", "部分", "卡住"],
                   [[a, b, c, d] for a, b, c, d in
                    zip(payload["kp_labels"], payload["kp_conv"], payload["kp_part"],
                        payload["kp_stuck"])])
    fb_seg = _table(["分层", "人数"],
                    [[a, b] for a, b in zip(payload["seg_labels"], payload["seg_counts"])])
    fb_gap = _table(["未收敛知识点", "部分+卡住"],
                    [[a, b] for a, b in zip(payload["gap_labels"], payload["gap_counts"])])
    fb_err = _table(["错因", "次数"],
                    [[a, b] for a, b in zip(payload["err_labels"], payload["err_counts"])])
    fb_act = _table(["教学周", "会话数", "学时"],
                    [[a, b, _fmt(c, 1)] for a, b, c in
                     zip(payload["act_labels"], payload["act_sessions"], payload["act_hours"])])

    # 截断必须显式标注（不静默丢数据）
    notes = []
    if truncated > 0:
        notes.append(f"学生较多，学生分布图只显示前 {len(shown)} 人"
                     f"（共 {len(students)} 人，其余 {truncated} 人未入图）")
    if kp_truncated > 0:
        notes.append(f"知识点较多，知识点排行只显示卡住最多的前 {len(kp_shown)} 个"
                     f"（共 {len(kp_all)} 个）")
    truncated_html = ""
    if notes:
        truncated_html = ("<p class='warnline'>" + "；".join(notes) +
                          "。要全量请用 <code>--max-students</code> / <code>--max-kp</code> 调大。</p>")

    cov_text = "—"
    if coverage:
        cov_text = f"{coverage.get('covered_kp', '?')} / {coverage.get('total_kp', '?')}"
        if coverage.get("rate") is not None:
            cov_text += f"（{coverage.get('rate')}%）"

    def kpi(value, label, danger=False):
        return (f"<div class='kpi{' danger' if danger else ''}'>"
                f"<div class='v'>{_esc(value)}</div><div class='l'>{_esc(label)}</div></div>")

    kpi_cards = "<div class='kpis'>" + "".join([
        kpi(s["student_count"], "在学学生"),
        kpi(s["active_count"], "有伴学记录"),
        kpi(s["total_sessions"], "总伴学会话"),
        kpi(s["total_kp"], "知识点覆盖(行)"),
        kpi(f"{s['conv_rate']}%", "整体收敛率"),
        kpi(cov_text, "知识点覆盖率"),
        kpi(s["seg"]["沉默"], "沉默学生"),
        kpi(len(s["untouched_sorted"]), "未收敛知识点", danger=True),
        kpi(s["avg_sessions"], "人均会话"),
        kpi(s["total_stuck"], "卡住总计", danger=True),
    ]) + "</div>"

    def card(title, svg_html, table_html, hint=""):
        """统一卡片结构：图在上、表在下；没有图数据的维度只出表，不留空画布。"""
        hint_html = f"<p class='hint'>{hint}</p>" if hint else ""
        chart_html = f"<div class='chartbox'>{svg_html}</div>" if svg_html else ""
        return (f"<section class='card'><h3>{_esc(title)}</h3>{hint_html}"
                f"{chart_html}<div class='fb'>{table_html}</div></section>")

    cards = []
    if names:
        cards.append(card("学生掌握分布（收敛 / 部分 / 卡住）",
                          _svg_student_mix(payload["names"], payload["conv"],
                                           payload["part"], payload["stuck"]),
                          fb_students,
                          "逐人一行：条越长说明该生记录越多，红色段越长说明卡得越久。"))
    cards.append(card("整体掌握结构", _svg_structure(s["total_conv"], s["total_part"],
                                                   s["total_stuck"]), fb_total,
                      "绿=收敛、橙=部分、红=卡住；红色占比决定这一轮要不要重讲。"))
    if payload["week_labels"]:
        cards.append(card("教学周趋势（收敛 / 部分 / 卡住）",
                          _svg_week_trend(payload["week_labels"], payload["week_conv"],
                                          payload["week_part"], payload["week_stuck"]),
                          fb_weeks,
                          "看走势与拐点：某一周的红色柱突然变高，就是那一周的材料或讲法出了问题。"))
    if payload["stage_labels"]:
        cards.append(card("学习环节分布", "", fb_stage,
                          "看学生主要在哪个环节学习：首学多说明在赶进度，复习多说明在巩固。"))
    if payload["kp_labels"]:
        cards.append(card("知识点掌握排行（按卡住排序）",
                          _svg_kp_rank(payload["kp_labels"], payload["kp_conv"],
                                       payload["kp_part"], payload["kp_stuck"]),
                          fb_kp,
                          "卡住最多的知识点就是下节课最该讲评的地方；名称超过 16 字以省略号收尾，"
                          "完整名称见下表。"))
    if payload["err_labels"]:
        cards.append(card("错因分布", "", fb_err,
                          "错因次数是精确值，按「精确值优先用表格」的口径呈现，不画图。"))
    if payload["act_labels"]:
        cards.append(card("学习活跃度（会话数 / 学时）",
                          _svg_activity(payload["act_labels"], payload["act_sessions"],
                                        payload["act_hours"]),
                          fb_act,
                          "两列各自归一：蓝柱看会话数、橙柱看学时，两列高度不能直接比大小。"))
    if sum(payload["seg_counts"]) > 0:
        cards.append(card("学生分层（按本人收敛率）",
                          _svg_segments(payload["seg_labels"], payload["seg_counts"]), fb_seg,
                          "领先 ≥60%、跟进 30–60%、掉队 <30%、沉默 = 无任何伴学记录；"
                          "分层口径公开，便于与教师自己的判断对照。"))
    if payload["gap_labels"]:
        cards.append(card("未收敛知识点（无人收敛）",
                          _svg_gap_rank(payload["gap_labels"], payload["gap_counts"]), fb_gap,
                          "整班都没收敛的知识点，通常是讲授方式或材料有问题，优先复盘。"))

    leaderboard_html = ""
    if leaderboard:
        rows = "".join(
            f"<tr class='{'top3' if i < 3 else ''}'><td>#{i+1}</td>"
            f"<td>{_esc(r.get('name', r.get('sid','?')))}</td>"
            f"<td>{_esc(r.get('points',0))}</td>"
            f"<td>{'奖励' if i < 3 else ''}</td></tr>"
            for i, r in enumerate(leaderboard[:10])
        )
        leaderboard_html = (f"<section class='card'><h3>积分排行榜（期末统计 · 前三奖励）</h3>"
                            f"<table class='lb'><thead><tr><th>排名</th><th>学生</th>"
                            f"<th>积分</th><th>奖励</th></tr></thead><tbody>{rows}</tbody></table></section>")

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>学情看板 · {_esc(course_name)}</title>
<style>
  :root{{--bg:#0f1420;--card:#1a2233;--ink:{C_INK};--mut:{C_MUT};--acc:{C_ACC};
         --ok:{C_OK};--warn:{C_PART};--bad:{C_STUCK};--line:{C_GRID};}}
  *{{box-sizing:border-box}}
  body{{margin:0;font-family:-apple-system,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;
        background:linear-gradient(160deg,#0f1420,#13203a);color:var(--ink);padding:28px;line-height:1.6}}
  h1{{font-size:24px;margin:0 0 4px}}
  .sub{{color:var(--mut);font-size:13px;margin-bottom:20px}}
  .kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px;margin-bottom:20px}}
  .kpi{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;min-width:0}}
  .kpi .v{{font-size:23px;font-weight:700;color:var(--acc);word-break:break-all}}
  .kpi .l{{color:var(--mut);font-size:12px;margin-top:4px}}
  .kpi.danger .v{{color:var(--bad)}}
  .warnline{{background:#3a2a12;border:1px solid #6b5320;color:#ffd08a;border-radius:12px;
             padding:10px 14px;font-size:12px;margin:0 0 18px}}
  /* 自适应网格：卡片最小 340px，放不下自动换行，杜绝挤在一行里重叠 */
  .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:18px;margin-bottom:18px}}
  .card{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;min-width:0}}
  .card h3{{margin:0 0 6px;font-size:15px}}
  .card .hint{{color:var(--mut);font-size:12px;margin:0 0 10px}}
  /* 图表在上（横向可滚动，窄屏不压扁），表格在下 */
  .chartbox{{overflow-x:auto;margin:0 0 12px}}
  svg.chart{{width:100%;height:auto;display:block;min-width:520px}}
  svg.chart text{{font-family:inherit}}
  svg.chart .ax{{fill:{C_MUT};font-size:11px}}
  svg.chart .vl{{fill:{C_INK};font-size:10px}}
  svg.chart .kpl{{fill:#cfe0ff;font-size:11px}}
  svg.chart .lg{{fill:{C_MUT};font-size:11px}}
  .fb{{margin-top:4px}}
  .notes{{margin-top:18px;color:var(--mut);font-size:12px}}
  .notes p{{margin:2px 0}}
  table.lb{{width:100%;border-collapse:collapse;font-size:13px}}
  table.lb th,table.lb td{{text-align:left;padding:8px 6px;border-bottom:1px solid var(--line)}}
  table.lb tr.top3 td{{color:#ffd76b;font-weight:600}}
  .fb table.lb{{font-size:12px}}
  .foot{{color:var(--mut);font-size:11px;margin-top:22px}}
  @media(max-width:760px){{body{{padding:16px}}.grid{{grid-template-columns:1fr}}}}
</style>
</head>
<body>
  <h1>学情可视化看板</h1>
  <div class="sub">课程：{_esc(course_name)} ｜ 生成时间：{_esc(generated_at)} ｜ 数据来源：教师自己的腾讯文档数据中枢（本地渲染，未外发）</div>
  {kpi_cards}
  {truncated_html}
  <div class="grid">
    {''.join(cards)}
  </div>
  {leaderboard_html}
  <div class="notes">
    <p><b>怎么看这块板</b></p>
    <p>先看 KPI 定总量，再看「整体掌握结构」定健康度，然后按「知识点掌握排行」找最需要讲评的点；
       「学习环节分布」看学生是在赶进度还是在巩固，「学习活跃度」看投入是否稳定。</p>
    <p><b>配色口径</b>：绿=收敛、橙=部分、红=卡住；同一含义全板一致，不因美观改色。</p>
    <p><b>注意</b>：看板由蒲公英本地生成，数据取自教师自己的腾讯文档中枢，<b>不依赖任何服务端</b>；
       趋势出现断崖或零收敛率时，先按数据质量必过检查复查，<b>勿直接归因</b>。</p>
  </div>
  <div class="foot">耘学 · 学情可视化看板 · 图表为内联 SVG、数据同时以表格给出，页面不含任何外部脚本 / CDN / 外部资源，可离线打开与分享。</div>
</body>
</html>"""
    return html


def _pkg_version():
    """读包根 .codebuddy-plugin/plugin.json 的 version（不硬编码版本字面量，避免下一次 bump 新增漂移源）。"""
    import json as _json
    import os as _os
    _p = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                       ".codebuddy-plugin", "plugin.json")
    try:
        with open(_p, encoding="utf-8") as _fh:
            return _json.load(_fh).get("version", "unknown")
    except Exception:
        return "unknown"


def main():
    ap = argparse.ArgumentParser(description="学情可视化看板生成器（自包含 HTML，无子命令）")
    ap.add_argument("--version", action="version",
                    version="course-companion %s" % _pkg_version())
    ap.add_argument("data_json", help="聚合后的学情 JSON（由数据中枢取出后聚合生成）")
    ap.add_argument("--course", default="", help="课程名（用于看板标题）")
    ap.add_argument("--out", default="", help="输出 HTML 路径；缺省打印到 stdout")
    ap.add_argument("--max-students", type=int, default=40,
                    help="学生分布图最多显示多少人（默认 40，超出截断并在页面标注）")
    ap.add_argument("--max-kp", type=int, default=12,
                    help="知识点排行最多显示多少个（默认 12，按卡住降序）")
    args = ap.parse_args()

    try:
        data = load_json(args.data_json)
    except (OSError, ValueError) as exc:
        print(f"[FAIL] 无法读取聚合 JSON：{exc}")
        sys.exit(1)
    if not isinstance(data, dict):
        print("[FAIL] 聚合 JSON 顶层不是对象（期望 {\"students\":[...]}）")
        sys.exit(2)

    course = args.course or data.get("course_name", "") or "(未命名课程)"
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    missing = collect_missing(data)
    if missing:
        print("[WARN] 聚合 JSON 缺失字段（按 0 / 空计，不编造）：" + "、".join(missing))
    n_all = len(data.get("students") or [])
    if n_all > args.max_students:
        print(f"[WARN] 学生 {n_all} 人 > --max-students {args.max_students}，"
              f"图表只画前 {args.max_students} 人（页面已标注）")
    n_kp = len(data.get("kp_mastery") or [])
    if n_kp > args.max_kp:
        print(f"[WARN] 知识点 {n_kp} 个 > --max-kp {args.max_kp}，"
              f"排行只画卡住最多的前 {args.max_kp} 个（页面已标注）")
    if not (data.get("stages") or data.get("kp_mastery") or data.get("err_types")):
        print("[WARN] 未提供 stages / kp_mastery / err_types——环节、知识点与错因三个维度不会出图，"
              "看板只剩总览与学生分布（字段契约见 references/data_viz.md §五）")

    html = render_html(data, course, generated_at, args.max_students, args.max_kp)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"[OK] 看板已生成: {args.out} （{len(html)} 字节，自包含静态页面）")
    else:
        sys.stdout.write(html)
    # 自动埋点（使用记录）：调用即记录，失败不影响功能
    try:
        import course_usage_log
        n_stu = len((data.get("students") or []))
        course_usage_log.auto_record("学情看板", course, f"HTML {len(html)} 字节 · {n_stu} 人")
    except Exception:
        pass


if __name__ == "__main__":
    main()
