#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
课程伴学 · 学生端学习预警（course_warn.py）

功能（对应需求条目：学生端学习预警）
----------------------------------------
- 信号源：Usage 文件 `summaries`（每行含 `学号` + `时间` + `时长`(duration_min)）。
- 配置：Hub `term_config` 的 `warn_idle_days` / `warn_deficit_ratio` / `warn_enabled`。
- 检测（学生在每次会话开场自检时执行）：
  1. 读该生 summaries，取 `max(时间)=最后活跃`，`gap = 今天 - 最后活跃`；
     若 `gap > warn_idle_days` → **超期未学预警**（带教学周上下文）。
  2. 本周（按教学周）累计 `时长` < `周建议学时 × warn_deficit_ratio` → **需补学时预警**。
  3. 同一预警 24h 内只提示一次（用 `last_warn_time` 去重，可放 summaries 备注/独立字段）。
- 话术分级：首次轻提醒；超阈值 2 倍升级提醒并给出出口。不阻塞伴学。

设计要点
--------
- 纯标准库；输出纯文本标记，避免 GBK 控制台 emoji 崩溃。
- 全部为纯函数，便于外部调用（无副作用，可在任意宿主里直接复用）。
- 未录校历时 `teach_week` 回退 ISO 周并标注「未对齐校历」，不阻断。

用法
----
    python3 course_warn.py check --summaries <summaries.json> --student <学号> \
        --calendar <cal.json> --term-config <tc.json> --today <YYYY-MM-DD> \
        [--last-warn <ISO时间>]
输出 JSON：{"suppressed": bool, "teach_week": str, "warnings": [ {type,level,message}, ... ]}

    python3 course_warn.py review --usage <usage.json> --student <学号> --today <YYYY-MM-DD>
    python3 course_warn.py goal --summaries <s.json> --usage <u.json> --student <学号> --today <YYYY-MM-DD>
    python3 course_warn.py laggards --summaries <s.json> [--usage <u.json>] [--roster <r.json>] \
        --today <YYYY-MM-DD> [--min-hours 3]     # 教师端：本周未学 / 欠学时名单（只出名单与学时）

退出码：0 成功 / 1 校验失败 / 2 用法错误或通道问题
"""

import argparse
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))

# —— 内置默认阈值：term_config 未配置时**自动兜底**，保证预警不因缺配置而静默失效——
# 与 teacher_setup.md §2.0.4 登记的默认值保持一致（单一真源，改这里要同步那份文档）。
DEFAULT_WARN_IDLE_DAYS = 7
DEFAULT_WARN_DEFICIT_RATIO = 0.7
DEFAULT_REQUIRED_HOURS_PER_WEEK = 3.0


def _load_calendar_mod():
    spec = importlib.util.spec_from_file_location(
        "course_calendar", os.path.join(HERE, "course_calendar.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


try:
    _cal = _load_calendar_mod()
except Exception:  # pragma: no cover
    _cal = None


def _norm(s):
    return (s or "").strip()


def _norm_rows(x):
    """把数据通道取回的原始结构展平成扁平行。

    支持三种入参：
      - 扁平行数组：[{"学号":"0000", ...}, ...] —— 原样返回；
      - data plane 原始结构：{"records":[{"field_values":[{"field":"学号",
        "text_value":{"items":[{"text":"0000"}]}}]}]} —— 展平为扁平行数组；
      - 其他形态：抛 ValueError（**不静默返回空**）。

    为什么要显式抛错：过去只认扁平行，喂原结构时会迭代到字典的键字符串，
    匹配不到任何字段 → 结果为空且**不报错**，预警 / 到期复习 / 目标进度三条链路
    全部假阴性（看起来像"没有到期项"，实则是"没识别到任何行"）。
    """
    if isinstance(x, list):
        return x
    if isinstance(x, dict) and isinstance(x.get("records"), list):
        out = []
        for rec in x["records"]:
            if not isinstance(rec, dict):
                continue
            row = {}
            for fv in (rec.get("field_values") or []):
                if not isinstance(fv, dict):
                    continue
                field = fv.get("field")
                if not field:
                    continue
                items = (fv.get("text_value") or {}).get("items") or []
                row[field] = "".join(i.get("text", "") for i in items if isinstance(i, dict))
            if row:
                out.append(row)
        return out
    raise ValueError("未识别的入参形态：期望扁平行数组或 {records:[...]}，请确认已展平")


def _check_columns(rows, label):
    """展平后仍无中文列 → 显式提示（不要把「没数据」和「没到期项」混为一谈）。"""
    if not rows:
        return
    keys = set()
    for r in rows[:5]:
        if isinstance(r, dict):
            keys |= set(r.keys())
    if not keys & {"学号", "时间", "知识点", "结果", "时长"}:
        sys.stderr.write("[WARN] %s 里没有识别到中文列名（学号/时间/知识点/结果/时长），"
                        "入参可能未展平——结果为空不代表没有到期项\n" % label)


def _row_get(row, *candidates):
    for c in candidates:
        if c in row and row[c] not in (None, ""):
            return row[c]
    return None


def _parse_dt(s):
    s = _norm(s)
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:19], fmt)
        except Exception:
            continue
    return None


def _student_rows(summaries, student_id):
    sid = _norm(student_id)
    out = []
    for r in (summaries or []):
        if _norm(_row_get(r, "学号", "student_id")) == sid:
            out.append(r)
    return out


def last_active_date(summaries, student_id):
    """该生最后活跃日期（date）；无记录返回 None。"""
    best = None
    for r in _student_rows(summaries, student_id):
        dt = _parse_dt(_row_get(r, "时间", "session_time", "date"))
        if dt and (best is None or dt > best):
            best = dt
    return best.date() if best else None


def idle_gap_days(summaries, student_id, today):
    """超期未学天数；无记录返回 None（由调用方按缺勤口径处理）。"""
    la = last_active_date(summaries, student_id)
    if la is None:
        return None
    return (today - la).days


def week_duration_min(summaries, student_id, calendar, today):
    """该生「当前教学周」累计时长（分钟）+ 教学周标签。"""
    tw_label = "未知周"
    if _cal is not None:
        try:
            tw_label, _ = _cal.teach_week_label(calendar, today.isoformat())
        except Exception as e:
            _emit("!", "校历解析失败，回退 ISO 周：%s" % e)
    if tw_label == "未知周":
        # 无 _cal 兜底：手写 ISO 周
        try:
            y, w, _ = today.isocalendar()
            tw_label = "%d-W%02d" % (y, w)
        except Exception:
            pass
    total = 0
    for r in _student_rows(summaries, student_id):
        rdt = _parse_dt(_row_get(r, "时间", "session_time", "date"))
        if rdt is None:
            continue
        # 仅累计「当前教学周」内的会话（用教学周标签对齐）
        rlabel = tw_label
        if _cal is not None:
            try:
                rlabel, _ = _cal.teach_week_label(calendar, rdt.date().isoformat())
            except Exception as e:
                _emit("!", "校历解析失败，回退 ISO 周：%s" % e)
        if rlabel != tw_label:
            continue
        try:
            total += float(_row_get(r, "时长", "duration_min") or 0)
        except (TypeError, ValueError):
            continue
    return total, tw_label


def should_suppress(last_warn_time, now):
    """24h 去重：距上次提醒不足 24h 则抑制（返回 True）。"""
    if not last_warn_time:
        return False
    dt = _parse_dt(last_warn_time)
    if dt is None:
        return False
    return (now - dt) < timedelta(hours=24)


def evaluate_warning(summaries, student_id, calendar, term_config, today,
                     last_warn_time=None):
    """返回 {suppressed, teach_week, warnings:[...], config_status}。

    warnings 每项：{type, level, message}。type ∈ {idle, deficit}。
    config_status：本次评估用的阈值来源与是否用了默认值——**供调用方回报，
    避免「没提醒」被误当成「学生很自觉」**。
    """
    tc = term_config or {}
    # —— 自动兜底：term_config 缺失/缺键时用内置默认，**不因未配置而静默失效**——
    warn_enabled = tc.get("warn_enabled", True)
    idle_days = tc.get("warn_idle_days", DEFAULT_WARN_IDLE_DAYS)
    ratio = tc.get("warn_deficit_ratio", DEFAULT_WARN_DEFICIT_RATIO)
    req_hours = tc.get("required_hours_per_week")
    if req_hours in (None, ""):
        req_hours = DEFAULT_REQUIRED_HOURS_PER_WEEK

    config_status = {
        "source": "term_config" if tc else "builtin_default",
        "used_defaults": sorted([
            k for k, v in (
                ("warn_idle_days", DEFAULT_WARN_IDLE_DAYS),
                ("warn_deficit_ratio", DEFAULT_WARN_DEFICIT_RATIO),
                ("required_hours_per_week", DEFAULT_REQUIRED_HOURS_PER_WEEK),
            ) if tc.get(k) in (None, "")
        ]),
        "warn_enabled": bool(warn_enabled),
        "has_calendar": bool(calendar),
        "thresholds": {
            "warn_idle_days": idle_days,
            "warn_deficit_ratio": ratio,
            "required_hours_per_week": req_hours,
        },
    }

    tw_label = "未知周"
    if _cal is not None:
        try:
            tw_label, aligned = _cal.teach_week_label(calendar, today.isoformat())
            if not aligned:
                tw_label = tw_label + "(未对齐校历)"
        except Exception as e:
            _emit("!", "校历解析失败，回退 ISO 周：%s" % e)

    result = {"suppressed": False, "teach_week": tw_label, "warnings": [],
              "config_status": config_status}
    if not warn_enabled:
        config_status["source"] = "disabled_by_teacher"
        return result

    now = datetime.combine(today, datetime.min.time()) if not isinstance(today, datetime) else today
    if should_suppress(last_warn_time, now):
        result["suppressed"] = True
        return result

    # 1) 超期未学
    gap = idle_gap_days(summaries, student_id, today)
    if gap is not None and gap > int(idle_days):
        level = "升级提醒" if gap > 2 * int(idle_days) else "轻提醒"
        result["warnings"].append({
            "type": "idle",
            "level": level,
            "message": "第 %s 你已 %d 天未学习，建议安排一次伴学（或约个固定学习时间）。"
                       % (tw_label, gap),
        })

    # 2) 需补学时（req_hours 已兜底默认值，故**未配置也能判定**）
    try:
        req_min = float(req_hours) * 60.0
    except (TypeError, ValueError):
        req_min = DEFAULT_REQUIRED_HOURS_PER_WEEK * 60.0
    if req_min > 0:
        dur, _ = week_duration_min(summaries, student_id, calendar, today)
        threshold = req_min * float(ratio)
        if dur < threshold:
            level = "升级提醒" if dur < threshold * 0.5 else "轻提醒"
            result["warnings"].append({
                "type": "deficit",
                "level": level,
                "message": "第 %s 本周累计学时 %.0f 分钟，低于建议的 %.0f 分钟（%.0f%%），建议补学。"
                           % (tw_label, dur, threshold, float(ratio) * 100),
            })

    return result


def _emit(prefix, msg):
    sys.stderr.write("[%s] course_warn: %s\n" % (prefix, msg))


class _InputError(Exception):
    """入参文件不可读 / 不是合法 JSON / 结构不符——受控失败，不让 traceback 冒到教师面前。"""


def _load_json_arg(path):
    """读入参 JSON；坏文件一律打印一行 [FAIL] 并抛 _InputError（调用方 return 2）。"""
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (ValueError, OSError):
        sys.stderr.write("[FAIL] 入参解析失败：%s\n" % os.path.basename(str(path) or "入参文件"))
        raise _InputError()


def _rows_arg(path, label):
    """读入参并展平；结构不符同样受控失败。"""
    if not path:
        return []
    try:
        return _norm_rows(_load_json_arg(path))
    except ValueError:
        sys.stderr.write("[FAIL] 入参解析失败：%s（期望扁平行数组或 {records:[...]}）\n"
                         % os.path.basename(str(path)))
        raise _InputError()


# ---------------------------------------------------------------------------
# -B 间隔重复提醒（艾宾浩斯：部分/卡住知识点 1/3/7 天后提议复习）
# ---------------------------------------------------------------------------
REVIEW_RESULTS = ("部分收敛", "卡住")


def due_reviews(summaries, student_id, today, intervals=(1, 3, 7)):
    """该生到期复习清单：部分/卡住的知识点，距最后一次练习 1/3/7 天。

    每个知识点只取最近一次记录；返回 [{kp, result, last_date, gap_days}]（按 kp 排序）。
    """
    latest = {}
    for r in _student_rows(summaries, student_id):
        kp = _norm(_row_get(r, "知识点", "kp"))
        res = _norm(_row_get(r, "结果", "result"))
        dt = _parse_dt(_row_get(r, "时间", "session_time", "date"))
        if not kp or dt is None:
            continue
        if kp not in latest or dt > latest[kp][1]:
            latest[kp] = (res, dt)
    out = []
    for kp, (res, dt) in latest.items():
        if res not in REVIEW_RESULTS:
            continue
        gap = (today - dt.date()).days
        if gap in intervals:
            out.append({"kp": kp, "result": res, "last_date": dt.date().isoformat(),
                        "gap_days": gap})
    out.sort(key=lambda x: x["kp"])
    return out


# ---------------------------------------------------------------------------
# -C 学习目标与进度追踪
# ---------------------------------------------------------------------------
def goal_progress(summaries, usage_rows, student_id, today,
                  target_hours=None, target_kps=None, calendar=None):
    """本周目标进度：学时（summaries 时长合计）+ 知识点数（usage 去重）对比学生自定目标。

    周口径与预警一致（当前教学周，无校历回退 ISO 周）。
    返回 {"week": 标签, "minutes": n（分钟，summaries 时长合计）, "hours_ratio": f|None,
          "kps": n, "kps_ratio": f|None, "met": bool}。
    """
    tw_label = "未知周"
    if _cal is not None:
        try:
            tw_label, aligned = _cal.teach_week_label(calendar, today.isoformat())
            if not aligned:
                tw_label = tw_label + "(未对齐校历)"
        except Exception as e:
            _emit("!", "校历解析失败，回退 ISO 周：%s" % e)

    def _in_week(rdt):
        if _cal is not None:
            try:
                label, _ = _cal.teach_week_label(calendar, rdt.date().isoformat())
                return label == tw_label.split("(")[0]
            except Exception as e:
                _emit("!", "校历解析失败，回退 ISO 周：%s" % e)
        try:
            y, w, _ = rdt.isocalendar()
            return "%d-W%02d" % (y, w) == tw_label.split("(")[0]
        except Exception as e:
            # 只写阶段名与异常类型，绝不写学号 / 学情数据
            print(f"[warn] 教学周回退: {type(e).__name__}", file=sys.stderr)
            return False

    minutes = 0.0
    for r in _student_rows(summaries, student_id):
        rdt = _parse_dt(_row_get(r, "时间", "session_time", "date"))
        if rdt is None or not _in_week(rdt):
            continue
        try:
            minutes += float(_row_get(r, "时长", "duration_min") or 0)
        except (TypeError, ValueError):
            continue

    kps = set()
    for r in (usage_rows or []):
        if _norm(_row_get(r, "学号", "student_id")) != _norm(student_id):
            continue
        rdt = _parse_dt(_row_get(r, "时间", "date", "session_time"))
        if rdt is None or not _in_week(rdt):
            continue
        kp = _norm(_row_get(r, "知识点", "kp"))
        if kp:
            kps.add(kp)

    hours_ratio = (minutes / 60.0 / float(target_hours)) if target_hours else None
    kps_ratio = (len(kps) / float(target_kps)) if target_kps else None
    met = True
    if target_hours:
        met = met and minutes >= float(target_hours) * 60.0
    if target_kps:
        met = met and len(kps) >= int(target_kps)
    return {"week": tw_label, "minutes": minutes, "hours_ratio": hours_ratio,
            "kps": len(kps), "kps_ratio": kps_ratio, "met": met}


def _coerce_val(v):
    """云端 term_config 的「值」列类型化（'7'→7.0 / 'true'→True / 其余原样）。"""
    if isinstance(v, str):
        s = v.strip()
        low = s.lower()
        if low in ("true", "是", "yes", "开"):
            return True
        if low in ("false", "否", "no", "关"):
            return False
        try:
            return float(s)
        except ValueError:
            return s
    return v


def _norm_term_config(x):
    """云端读出的 [{参数,值}] 行列表 → {参数:值} dict；dict 原样透传。"""
    if isinstance(x, dict):
        return x
    if isinstance(x, list):
        out = {}
        for r in x:
            if not isinstance(r, dict):
                continue
            k = str(r.get("参数") or r.get("key") or r.get("name") or "").strip()
            if not k:
                continue
            v = r.get("值", r.get("value"))
            out[k] = _coerce_val(v)
        return out
    return {}


def _norm_calendar(x, tc=None):
    """云端读出的 [{week_no,week_start,...}] 行列表 → {term, weeks:[...]}；dict 原样透传。"""
    if isinstance(x, dict):
        return x
    if isinstance(x, list):
        rows = [r for r in x if isinstance(r, dict) and r.get("week_no") is not None]
        rows.sort(key=lambda r: int(r.get("week_no") or 0))
        cal = {"weeks": rows}
        tcd = _norm_term_config(tc) if tc else {}
        cal["term"] = tcd.get("term") or tcd.get("学期") or "term"
        for k in ("term_start", "total_weeks"):
            if tcd.get(k) is not None:
                cal[k] = tcd[k]
        return cal
    return x


def _cmd_check(args):
    try:
        summaries = _rows_arg(args.summaries, "summaries")
        _check_columns(summaries, "summaries")
        cal_raw = _load_json_arg(args.calendar) if args.calendar else None
        tc = _norm_term_config(_load_json_arg(args.term_config) if args.term_config else {})
    except _InputError:
        return 2
    cal = _norm_calendar(cal_raw, tc) if cal_raw is not None else None
    today = _parse_dt(args.today)
    if today is None:
        _emit("FAIL", "today 解析失败: %s" % args.today)
        return 2
    today = today.date()
    res = evaluate_warning(summaries, args.student, cal, tc, today, args.last_warn)
    print(json.dumps(res, ensure_ascii=False))
    return 0


def _cmd_review(args):
    # 数据源首选 usage（「结果」列在 usage 表；summaries 无结果列会恒空转）。
    # --summaries 保留向后兼容，但仅当未提供 --usage 时使用。
    if getattr(args, "usage", ""):
        try:
            rows = _rows_arg(args.usage, "学情")
        except _InputError:
            return 2
    elif getattr(args, "summaries", ""):
        try:
            rows = _rows_arg(args.summaries, "学情")
        except _InputError:
            return 2
    else:
        _emit("FAIL", "需要 --usage <usage.json>（首选）或 --summaries <summaries.json>")
        return 2
    _check_columns(rows, "学情")
    today = _parse_dt(args.today)
    if today is None:
        _emit("FAIL", "today 解析失败: %s" % args.today)
        return 2
    today = today.date()
    intervals = tuple(int(x) for x in str(args.intervals).split(",") if x.strip())
    res = due_reviews(rows, args.student, today, intervals)
    print(json.dumps({"due": res}, ensure_ascii=False))
    return 0


def _cmd_goal(args):
    try:
        summaries = _rows_arg(args.summaries, "summaries") if args.summaries else []
        usage = _rows_arg(args.usage, "学情") if args.usage else []
        _check_columns(usage, "学情")
        cal_raw = _load_json_arg(args.calendar) if args.calendar else None
    except _InputError:
        return 2
    cal = _norm_calendar(cal_raw) if cal_raw is not None else None
    today = _parse_dt(args.today)
    if today is None:
        _emit("FAIL", "today 解析失败: %s" % args.today)
        return 2
    today = today.date()
    res = goal_progress(summaries, usage, args.student, today,
                        args.target_hours, args.target_kps, cal)
    print(json.dumps(res, ensure_ascii=False))
    return 0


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


# ---------------------------------------------------------------------------
# F1 教师端「本周未学名单 / 欠学时」一键导出（laggards）
# 只输出 学号 / 姓名 / 本周学时 / 欠学时 / 最近学习日；
# **不含对话原文、不含定位 ID、不含他人学情明细**。
# ---------------------------------------------------------------------------
LAGGARD_HEADER = ("学号", "姓名", "本周学时(min)", "欠学时(min)", "最近学习日")
# 与 `references/data_contract.md` §8 不变量 3 同口径：测试号 / 空学号 / 教师端行 / 来源=测试 行
# 不进任何统计（来源=测试 只走平时分口径，不进未学名单与学习预警）。
TEST_IDS = frozenset({"0000"})
TEST_SOURCES = frozenset({"测试"})


def _survey_row(row):
    """该行是否参与「未学名单」统计（与聚合前过滤同一口径）。"""
    sid = _norm(_row_get(row, "学号", "student_id", "sid"))
    if not sid or sid in TEST_IDS:
        return False
    src = _norm(_row_get(row, "来源", "source"))
    if src == "教师端":
        return False
    if src in TEST_SOURCES:
        return False
    return True


def _course_matches(row, course):
    """给了 --course 时，只认该课程行（名册/学情里没写课程列的视为本课）。"""
    if not course:
        return True
    got = _norm(_row_get(row, "课程", "course"))
    return (not got) or got == _norm(course)


def _all_student_ids(usage, summaries, roster=None, course=None):
    """usage ∪ summaries ∪ roster 里的全部学号（去重排序）。

    **名册必须并入**：本能力要回答的是「这周谁没学」，而从未学过的人在 usage /
    summaries 里一条记录都没有——只遍历这两张表会把最该催的学生漏掉。
    `course` 给了就按 (学号, 课程) 限定到本课，避免别的课的名册混进来。
    """
    ids = set()
    for rows in (usage or [], summaries or [], roster or []):
        for r in rows:
            if not isinstance(r, dict):
                continue
            if not _survey_row(r) or not _course_matches(r, course):
                continue
            ids.add(_norm(_row_get(r, "学号", "student_id", "sid")))
    return sorted(ids)


def _name_of(roster, summaries, sid):
    """姓名优先取名册，其次取 summaries 自带列，都没有则「—」（不编造）。"""
    for rows in (roster or [], summaries or []):
        for r in rows:
            if _norm(_row_get(r, "学号", "student_id", "sid")) == sid:
                nm = _norm(_row_get(r, "姓名", "name"))
                if nm:
                    return nm
    return "—"


def laggards_report(usage, summaries, calendar, term_config, today,
                    min_hours=None, roster=None, course=None):
    """返回 (表头, 行列表)。行 = [学号, 姓名, 本周学时(min), 欠学时(min), 最近学习日]."""
    tc = term_config or {}
    req_hours = min_hours if min_hours not in (None, "") else tc.get("required_hours_per_week")
    if req_hours in (None, ""):
        req_hours = DEFAULT_REQUIRED_HOURS_PER_WEEK
    try:
        req_min = float(req_hours) * 60.0
    except (TypeError, ValueError):
        req_min = DEFAULT_REQUIRED_HOURS_PER_WEEK * 60.0
    rows = []
    for sid in _all_student_ids(usage, summaries, roster, course):
        minutes, _label = week_duration_min(summaries, sid, calendar, today)
        deficit = max(0.0, req_min - minutes)
        if deficit <= 0:
            continue
        last = last_active_date(summaries, sid)
        rows.append([sid, _name_of(roster, summaries, sid),
                     "%.0f" % minutes, "%.0f" % deficit,
                     last.isoformat() if last else "—"])
    rows.sort(key=lambda r: -float(r[3]))
    return LAGGARD_HEADER, rows


def _cmd_laggards(args):
    try:
        summaries = _rows_arg(args.summaries, "summaries")
        _check_columns(summaries, "summaries")
        usage = _rows_arg(args.usage, "学情") if args.usage else []
        roster = _rows_arg(args.roster, "名册") if getattr(args, "roster", "") else []
        cal_raw = _load_json_arg(args.calendar) if args.calendar else None
        tc = _norm_term_config(_load_json_arg(args.term_config) if args.term_config else {})
    except _InputError:
        return 2
    cal = _norm_calendar(cal_raw, tc) if cal_raw is not None else None
    today = _parse_dt(args.today)
    if today is None:
        _emit("FAIL", "today 解析失败: %s" % args.today)
        return 2
    header, rows = laggards_report(usage, summaries, cal, tc, today.date(),
                                  getattr(args, "min_hours", None), roster,
                                  getattr(args, "course", None))
    print("| " + " | ".join(header) + " |")
    print("|" + "|".join(["---"] * len(header)) + "|")
    if rows:
        for r in rows:
            print("| " + " | ".join(r) + " |")
    else:
        print("| — | — | 0 | 0 | — |")
        _emit("OK", "本周无人欠学时（按建议学时口径）")
    return 0


def main(argv):
    parser = argparse.ArgumentParser(description="课程伴学学生端学习预警（check）与间隔复习/目标进度（review / goal）")
    parser.add_argument("--version", action="version",
                        version="course-companion %s" % _pkg_version())
    sub = parser.add_subparsers(dest="cmd")
    pc = sub.add_parser("check", help="评估某生预警（数据源用 --summaries，不需要 --usage）")
    pc.add_argument("--summaries", required=True, help="summaries JSON")
    pc.add_argument("--student", required=True, help="学号")
    pc.add_argument("--calendar", help="校历 JSON")
    pc.add_argument("--term-config", dest="term_config", help="学期参数 JSON")
    pc.add_argument("--today", required=True, help="今天 YYYY-MM-DD")
    pc.add_argument("--last-warn", dest="last_warn", help="上次提醒时间（ISO），用于 24h 去重")
    pc.set_defaults(func=_cmd_check)

    pr = sub.add_parser("review", help="到期复习清单（部分/卡住知识点 1/3/7 天；数据源用 --usage 首选，或 --summaries 向后兼容）")
    pr.add_argument("--usage", default="", help="usage JSON（注：首选数据源，「结果」列在此表）")
    pr.add_argument("--summaries", default="", help="summaries JSON（向后兼容；无 --usage 时使用）")
    pr.add_argument("--student", required=True, help="学号")
    pr.add_argument("--today", required=True, help="今天 YYYY-MM-DD")
    pr.add_argument("--intervals", default="1,3,7", help="到期天数，逗号分隔（默认 1,3,7）")
    pr.set_defaults(func=_cmd_review)

    pg = sub.add_parser("goal", help="本周目标进度（学时 + 知识点数；需 --summaries 与 --usage）")
    pg.add_argument("--summaries", help="summaries JSON（算学时）")
    pg.add_argument("--usage", help="usage 表 JSON（算知识点数）")
    pg.add_argument("--student", required=True, help="学号")
    pg.add_argument("--today", required=True, help="今天 YYYY-MM-DD")
    pg.add_argument("--target-hours", dest="target_hours", type=float, help="本周目标学时（小时）")
    pg.add_argument("--target-kps", dest="target_kps", type=int, help="本周目标知识点数")
    pg.add_argument("--calendar", help="校历 JSON")
    pg.set_defaults(func=_cmd_goal)

    pl = sub.add_parser("laggards", help="教师端：本周未学 / 欠学时名单（只出学号、姓名、学时；不含对话原文与定位 ID）")
    pl.add_argument("--usage", default="", help="usage JSON（取学生名单；可选）")
    pl.add_argument("--summaries", required=True, help="summaries JSON（算本周学时与最近学习日）")
    pl.add_argument("--calendar", help="校历 JSON")
    pl.add_argument("--term-config", dest="term_config", help="学期参数 JSON（取 required_hours_per_week）")
    pl.add_argument("--today", required=True, help="今天 YYYY-MM-DD")
    pl.add_argument("--min-hours", dest="min_hours", type=float,
                    help="本周建议学时（小时）；缺省取 term_config 的 required_hours_per_week，再缺省用内置 3.0")
    pl.add_argument("--roster", default="", help="名册 JSON（取姓名列，并让在册但从未学习的学生也进名单）")
    pl.add_argument("--course", default="", help="course_id（可选；给了就只统计该课程的名册行）")
    pl.set_defaults(func=_cmd_laggards)

    if not argv[1:]:
        parser.print_help(sys.stderr)
        return 2
    args = parser.parse_args(argv[1:])
    if not getattr(args, "func", None):
        parser.print_help(sys.stderr)
        return 2
    rc = args.func(args)
    # 自动埋点（使用记录）：调用即记录，失败不影响功能
    # 本包布局：course_warn.py 在包根、course_usage_log.py 在 scripts/——两个位置都试
    try:
        import os as _os
        here = _os.path.dirname(_os.path.abspath(__file__))
        for cand in (here, _os.path.join(here, "scripts")):
            if cand not in sys.path:
                sys.path.insert(0, cand)
        import course_usage_log
        course_usage_log.auto_record("学习预警·%s" % args.cmd, "",
                                     "student=%s" % getattr(args, "student", ""))
    except Exception as e:
        # 只写阶段名与异常类型，绝不写学号 / 学情数据
        print(f"[warn] 使用记录埋点: {type(e).__name__}", file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
