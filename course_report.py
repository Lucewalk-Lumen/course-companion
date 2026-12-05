#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
课程伴学 · 周/月学情分布报告（course_report.py）
退出码：0 成功 / 1 校验失败 / 2 用法错误或通道问题

功能（对应需求条目：周/月学情分布报告）
----------------------------------------
- 输入：Usage 文件 `usage` 表导出（按学生 × 知识点 一行） + 名册（算在册人数）
  + 可选 `summaries`（算人均会话数）+ 校历（教学周维度）+ 学期参数 + 课程知识点总数。
- 聚合维度：`teach_week`（教学周，缺省回退 ISO 周）按需再按自然月汇总。
- 输出：markdown 周报 / 月报（报告正文本地生成，不写回中枢）+ 可导出 CSV 供下载；
  报告存址落库见 push 子命令：--exec 一步直达写入 report 子表（写后翻页读回核对）；
  不带 --exec 只出载荷，写入走 course_tdoc.py 正常写路径。
- 隐私：报告仅含聚合与匿名化清单（卡住学生清单带学号——教师端可见，不向外暴露个人原文）。

设计要点
--------
- 纯标准库；输出纯文本标记，避免 GBK 控制台 emoji 崩溃。
- 所有聚合函数为纯函数，便于外部调用（无副作用，可在任意宿主里直接复用）。
- 聚合前先过「聚合前过滤」（口径见 `references/data_contract.md` §8 不变量 3）：教师端行 / 空学号 / 测试号(0000) / `来源=测试` 行一律剔除。

用法
----
    python3 course_report.py weekly  --usage <usage.json> --roster <roster.json> \
        [--calendar <cal.json>] [--term-config <tc.json>] [--kp-total N] \
        [--week 2026-秋-W3] [--out report.md] [--csv report.csv]
    python3 course_report.py monthly --usage <usage.json> --roster <roster.json> \
        [--calendar <cal.json>] [--term-config <tc.json>] [--kp-total N] \
        [--month 2026-09] [--out report.md] [--csv report.csv]
    python3 course_report.py push --kind <周报|月报> --period <周期> \
        [--md <report.md>] [--csv <report.csv>] [--generated-at "<时间>"]
    python3 course_report.py push --exec --course <course_id> --kind <周报|月报> \
        --period <周期> [--md <report.md>] [--csv <report.csv>] [--dry-run]
"""

import argparse
import csv
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime

# ---------- 复用 course_calendar 的教学周标签能力（同包根，学生端亦随包携带）----------
HERE = os.path.dirname(os.path.abspath(__file__))


def _load_calendar_mod():
    spec = importlib.util.spec_from_file_location(
        "course_calendar", os.path.join(HERE, "course_calendar.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


try:
    _cal = _load_calendar_mod()
except Exception:  # pragma: no cover - 仅当包根缺 course_calendar 时降级
    _cal = None


# 结果枚举（与 usage 表「结果」列对齐）
RESULT_CONVERGED = "已收敛"
RESULT_PARTIAL = "部分收敛"
RESULT_STUCK = "卡住"

# 过滤用的来源 / 测试号
# 「来源=测试」与「测试号 0000」同属测试行：只进平时分口径，不进任何学情聚合
# （`references/data_contract.md` §8 不变量 3，与 `course_warn.py` 的 TEST_SOURCES 同源）。
SOURCE_TEACHER = "教师端"
SOURCE_TEST = "测试"
TEST_STUDENT_ID = "0000"


def _norm(s):
    return (s or "").strip()


def _row_get(row, *candidates):
    """从一行里取第一个存在的候选键（中英文列名都兼容）。"""
    for c in candidates:
        if c in row and row[c] not in (None, ""):
            return row[c]
    return None


def normalize_row(row):
    """把（中英文皆可的）一行归一成内部 dict。"""
    sid = _row_get(row, "学号", "student_id")
    kp = _row_get(row, "知识点", "kp")
    result = _row_get(row, "结果", "result")
    phase = _row_get(row, "环节", "phase")
    # 历史行「苏格拉底引导」按「首学」口径计入聚合
    if _norm(phase) == "苏格拉底引导":
        phase = "首学"
    source = _row_get(row, "来源", "source")
    date = _row_get(row, "时间", "date", "session_time")
    teach_week = _row_get(row, "teach_week")
    week_iso = _row_get(row, "周次", "week")
    return {
        "student_id": sid,
        "kp": kp,
        "result": result,
        "phase": phase,
        "source": source,
        "date": date,
        "teach_week": teach_week,
        "week_iso": week_iso,
    }


def is_filtered(row):
    """聚合前过滤（口径见 `references/data_contract.md` §8 不变量 3）：
    教师端行 / 空学号 / 测试号(0000) / `来源=测试` 行一律剔除。
    """
    sid = _norm(row.get("student_id"))
    src = _norm(row.get("source"))
    if src in (SOURCE_TEACHER, SOURCE_TEST):
        return True
    if not sid:
        return True
    if sid == TEST_STUDENT_ID:
        return True
    return False


def resolve_week_key(row, calendar):
    """教学周分组键：优先 teach_week 列 → 周次(ISO) 列 → 校历算 → ISO 回退。"""
    tw = _norm(row.get("teach_week"))
    if tw:
        return tw
    wi = _norm(row.get("week_iso"))
    if wi:
        return wi
    date = _norm(row.get("date"))
    if date and _cal is not None:
        try:
            label, _ = _cal.teach_week_label(calendar, date)
            return label
        except Exception as e:
            _emit("!", "校历解析失败，回退 ISO 周：%s" % e)
    if date:
        try:
            d = datetime.strptime(date[:10], "%Y-%m-%d")
            y, w, _ = d.isocalendar()
            return "%d-W%02d" % (y, w)
        except Exception as e:
            # 只写阶段名与异常类型，绝不写学号 / 学情数据
            print(f"[warn] 教学周回退: {type(e).__name__}", file=sys.stderr)
    return "未知周"


def resolve_month_key(row):
    date = _norm(row.get("date"))
    if date:
        # 同时归一化斜杠/短横分隔符，避免 2026/09/08 与 2026-09-08 被 date[:7]
        # 切成 “2026/09” 而和 “2026-09” 落到不同月份桶（此前斜杠分隔符走降级路径）。
        d = _parse_date(date.replace("/", "-"))
        if d is not None:
            return d.strftime("%Y-%m")
    # 没有日期无法定位自然月；教学周标签缺少年月信息时不足以落到某自然月，
    # 返回“未知月”而非用年份段冒充月份（原实现返回年份前缀，会把不同周误归为一个“月”）。
    return "未知月"


def filter_student_rows(rows):
    out = []
    for r in rows:
        nr = normalize_row(r)
        if is_filtered(nr):
            continue
        out.append(nr)
    return out


def _parse_date(s):
    s = _norm(s)
    if not s:
        return None
    last_exc = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:19] if " " in s else s[:10], fmt)
        except Exception as e:
            last_exc = e  # 单格式不匹配属正常回退，全部失败后只留痕一次（避免刷屏）
            continue
    if last_exc is not None:
        # 只写阶段名与异常类型，绝不写学号 / 学情数据
        print(f"[warn] 日期解析: {type(last_exc).__name__}", file=sys.stderr)
    return None


def aggregate_week(rows, week_label, calendar=None):
    """对某一教学周的学生行做聚合，返回指标 dict。

    calendar 透传至 resolve_week_key，使“按校历定教学周”真正生效
    （此前调用方硬编码 calendar=None，导致校历功能形同虚设）。
    """
    wk_rows = [r for r in rows if resolve_week_key(r, calendar) == week_label]
    active = set()
    kp_records = 0
    converged = partial = stuck = 0
    kp_set = set()
    stuck_students = set()
    sessions = set()
    for r in wk_rows:
        sid = _norm(r.get("student_id"))
        if sid:
            active.add(sid)
        kp_records += 1
        res = _norm(r.get("result"))
        if res == RESULT_CONVERGED:
            converged += 1
        elif res == RESULT_PARTIAL:
            partial += 1
        elif res == RESULT_STUCK:
            stuck += 1
            if sid:
                stuck_students.add(sid)
        kp = _norm(r.get("kp"))
        if kp:
            kp_set.add(kp)
        d = _norm(r.get("date"))
        if sid and d:
            sessions.add((sid, d[:10]))
    total_res = converged + partial + stuck
    conv_rate = (converged / total_res) if total_res else 0.0
    return {
        "week": week_label,
        "active": sorted(active),
        "active_count": len(active),
        "kp_records": kp_records,
        "sessions": len(sessions),
        "converged": converged,
        "partial": partial,
        "stuck": stuck,
        "kp_covered": sorted(kp_set),
        "kp_covered_count": len(kp_set),
        "stuck_students": sorted(stuck_students),
        "conv_rate": conv_rate,
    }


def all_weeks(rows, calendar=None):
    return sorted({resolve_week_key(r, calendar) for r in rows})


def build_weekly_report(usage_rows, roster_ids, calendar=None, term_config=None,
                        kp_total=None, target_week=None):
    """生成某教学周的 markdown 周报。"""
    rows = filter_student_rows(usage_rows)
    enrolled = set(_norm(x) for x in (roster_ids or [])) if roster_ids else None
    enrolled_count = len(enrolled) if enrolled is not None else 0
    weeks = all_weeks(rows, calendar)
    if not weeks:
        return "> 该范围暂无学情记录，未生成周报（防空报）。"
    if target_week and target_week in weeks:
        wk_list = [target_week]
    elif target_week:
        return "> 指定教学周 %s 无学情记录，未生成周报。" % target_week
    else:
        wk_list = [weeks[-1]]  # 默认最新有数据的周

    lines = []
    for wk in wk_list:
        m = aggregate_week(rows, wk, calendar)
        lines.append("## 学情周报 · %s" % wk)
        lines.append("")
        active = m["active_count"]
        enrolled_disp = enrolled_count if enrolled_count else active
        lines.append("- **参与度**：活跃 %d / 在册 %d；人均会话 %.2f；KP 记录 %d 条"
                     % (active, enrolled_disp,
                        (m["sessions"] / active) if active else 0.0, m["kp_records"]))
        lines.append("- **掌握分布**：已收敛 %d / 部分收敛 %d / 卡住 %d（收敛率 %.1f%%）"
                     % (m["converged"], m["partial"], m["stuck"], m["conv_rate"] * 100))
        if m["stuck_students"]:
            lines.append("- **卡住学生**（高亮）：%s" % "、".join(m["stuck_students"]))
        # 知识点覆盖
        if kp_total:
            try:
                kt = int(kp_total)
            except (TypeError, ValueError):
                kt = 0
            if kt:
                covered = m["kp_covered_count"]
                lines.append("- **知识点覆盖**：本周覆盖 %d / 课程共 %d（%.1f%%）"
                             % (covered, kt, (covered / kt) * 100 if kt else 0))
        # 趋势（与上一教学周环比）
        idx = weeks.index(wk)
        if idx > 0:
            prev = aggregate_week(rows, weeks[idx - 1], calendar)
            prev_rate = prev["conv_rate"] * 100
            if enrolled is not None:
                cur_den = enrolled_disp if enrolled_disp else 0
                prev_den = len(enrolled) if enrolled_count else (prev["active_count"] or 1)
                cur_pct = (active / cur_den * 100) if cur_den else 0.0
                prev_pct = (prev["active_count"] / prev_den * 100) if prev_den else 0.0
                act_trend = "%+.1f%%" % (cur_pct - prev_pct)
            else:
                # 无名册则无法计算真实在册占比，禁止伪造“活跃度环比 0%”
                act_trend = "未提供名册/无数据"
            lines.append("- **趋势（环比上周）**：活跃度 %s、收敛率 %+.1f%%"
                         % (act_trend, m["conv_rate"] * 100 - prev_rate))
        # 异常
        if enrolled is not None:
            absent = sorted(enrolled - set(m["active"]))
            lines.append("- **异常**：缺勤学生 %d 人%s"
                         % (len(absent), ("（%s）" % "、".join(absent)) if absent else ""))
        else:
            # 无名册：不得伪造“缺勤 0 人”，显式标记无数据
            lines.append("- **异常**：未提供名册 / 无数据（缺勤率暂不统计）")
        lines.append("")
    return "\n".join(lines)


def build_monthly_report(usage_rows, roster_ids, calendar=None, term_config=None,
                         kp_total=None, target_month=None):
    """生成自然月聚合月报。"""
    rows = filter_student_rows(usage_rows)
    months = sorted({resolve_month_key(r) for r in rows})
    if not months:
        return "> 该范围暂无学情记录，未生成月报。"
    if target_month and target_month in months:
        m_list = [target_month]
    elif target_month:
        return "> 指定月份 %s 无学情记录，未生成月报。" % target_month
    else:
        m_list = [months[-1]]

    lines = []
    for mo in m_list:
        mo_rows = [r for r in rows if resolve_month_key(r) == mo]
        # 月报：把月内所有教学周的聚合再汇总
        weeks_in_month = sorted({resolve_week_key(r, calendar) for r in mo_rows})
        active = set()
        kp_records = 0
        conv = par = stu = 0
        kp_set = set()
        stuck_stu = set()
        for w in weeks_in_month:
            m = aggregate_week(mo_rows, w)
            active.update(m["active"])
            kp_records += m["kp_records"]
            conv += m["converged"]
            par += m["partial"]
            stu += m["stuck"]
            kp_set.update(m["kp_covered"])
            stuck_stu.update(m["stuck_students"])
        total_res = conv + par + stu
        rate = (conv / total_res) if total_res else 0.0
        lines.append("## 学情月报 · %s" % mo)
        lines.append("")
        lines.append("- **参与度**：活跃 %d 人；KP 记录 %d 条；覆盖教学周 %d 个"
                     % (len(active), kp_records, len(weeks_in_month)))
        lines.append("- **掌握分布**：已收敛 %d / 部分收敛 %d / 卡住 %d（收敛率 %.1f%%）"
                     % (conv, par, stu, rate * 100))
        if stuck_stu:
            lines.append("- **共性薄弱（卡住学生）**：%s" % "、".join(sorted(stuck_stu)))
        if kp_total:
            try:
                kt = int(kp_total)
            except (TypeError, ValueError):
                kt = 0
            if kt:
                lines.append("- **知识点覆盖**：本月覆盖 %d / 课程共 %d（%.1f%%）"
                             % (len(kp_set), kt, (len(kp_set) / kt) * 100 if kt else 0))
        lines.append("")
    return "\n".join(lines)


def write_csv(path, usage_rows, calendar=None):
    """导出「按教学周聚合」的 CSV（供教师下载）。"""
    rows = filter_student_rows(usage_rows)
    weeks = all_weeks(rows, calendar)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["教学周", "活跃学生数", "KP记录数", "已收敛", "部分收敛", "卡住",
                    "收敛率", "覆盖知识点数", "卡住学生"])
        for wk in weeks:
            m = aggregate_week(rows, wk, calendar)
            w.writerow([wk, m["active_count"], m["kp_records"], m["converged"],
                        m["partial"], m["stuck"], "%.1f%%" % (m["conv_rate"] * 100),
                        m["kp_covered_count"], "、".join(m["stuck_students"])])


def _emit(prefix, msg):
    sys.stderr.write("[%s] course_report: %s\n" % (prefix, msg))


# ---------------------------------------------------------------------------
# 报告落库（结果收口）：report 子表 add_records 载荷
# ---------------------------------------------------------------------------

# 一步直达（--exec）通道契约：service / tool 名与包内已工作代码
# （scripts/fetch_assets.py 的 smartsheet.* 实调）及 references/skill/data_plane.md
# 口径一致；正式调用前仍应以 `tdoc_schema tencent-docs <tool>` 实查参数定义为准。
TDOC_SERVICE = "tencent-docs"
TDOC_ADD_TOOL = "smartsheet.add_records"
TDOC_LIST_TOOL = "smartsheet.list_records"
TDOC_PAGE_LIMIT = 100  # 单页上限（data_plane.md 分页铁律：has_more=true 必须继续翻页）
TDOC_TIMEOUT = 120     # 秒，与 course_tdoc.py / fetch_assets.py 既有口径一致


def build_report_payload(report_kind, period_label, md_ref=None, csv_ref=None,
                         generated_at=None):
    """构造 report 子表写入载荷（smartsheet add_records 形态）。

    列标题口径：类型 / 周期 / 生成时间 / MD 存址 / CSV 存址（建库时按此建列；
    实际列名以线上表为准，此处为契约缺省）。
    """
    gen = generated_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _fv(field, text):
        return {"field": field, "text_value": {"items": [{"text": text or "", "type": "text"}]}}

    return {"records": [{"field_values": [
        _fv("类型", report_kind),
        _fv("周期", period_label),
        _fv("生成时间", gen),
        _fv("MD 存址", md_ref),
        _fv("CSV 存址", csv_ref),
    ]}]}


def _load_hub_entry(config_path, course_id):
    """读 data_hub_config.json，返回 courses.<course_id> 条目。

    定位缺失 / 配置不可读一律抛 _InputError（调用方 return 2）；
    报错信息只写异常类型名，不含任何 file_id / sheet_id（§7.2 定位 ID 保密红线）。
    """
    if not course_id:
        sys.stderr.write("[FAIL] --exec 需要同时指定 --course <course_id>\n")
        raise _InputError()
    if not os.path.isfile(config_path):
        sys.stderr.write("[FAIL] 找不到 data_hub_config.json（先完成建库回写定位）\n")
        raise _InputError()
    try:
        with open(config_path, "r", encoding="utf-8-sig") as fh:
            cfg = json.load(fh)
    except (ValueError, OSError):
        sys.stderr.write("[FAIL] 入参解析失败：data_hub_config.json\n")
        raise _InputError()
    entry = ((cfg or {}).get("courses") or {}).get(course_id) or {}
    usage_id = (entry.get("usage_file_id") or "").strip()
    report_sheet = ((entry.get("usage_sheet") or {}).get("report") or "").strip()
    if not (usage_id and report_sheet):
        # 不回显定位 ID；指引先懒创建 report 子表并回写定位
        sys.stderr.write(
            "[FAIL] report 子表定位缺失（usage_file_id / usage_sheet.report 未回写）——"
            "请先由智能体建 Usage report 子表并回写定位后再用 --exec\n")
        raise _InputError()
    return {"usage_file_id": usage_id, "report_sheet": report_sheet}


def _tdoc_call(tool, args_dict):
    """经包根 course_tdoc.py 通道执行一次 tdoc_call，返回 structuredContent。

    执行体定位复用 course_tdoc.py 既有链（包内 skills/tencent-docs/tencentdocs.py
    首选，TDOC_PY 环境变量可覆盖）。失败一律抛 _ExecError，报错只写异常类型名，
    不含定位 ID（§7.2 红线）。
    """
    cmd = [sys.executable, os.path.join(HERE, "course_tdoc.py"),
           "tdoc_call", TDOC_SERVICE, tool,
           json.dumps(args_dict, ensure_ascii=False)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=TDOC_TIMEOUT,
                           encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        sys.stderr.write("[FAIL] 通道超时（TimeoutExpired）——传输层问题可重试，"
                         "写超时先读回核对不要盲目重写\n")
        raise _ExecError()
    except (FileNotFoundError, OSError) as e:
        sys.stderr.write("[FAIL] 通道无法启动：%s\n" % type(e).__name__)
        raise _ExecError()
    if r.returncode != 0:
        sys.stderr.write("[FAIL] 通道执行失败（exit=%d）\n" % r.returncode)
        raise _ExecError()
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith('{"jsonrpc"'):
            continue
        try:
            resp = json.loads(line)
        except ValueError:
            continue
        if "error" in resp:
            msg = str((resp.get("error") or {}).get("message", ""))[:120]
            sys.stderr.write("[FAIL] %s 返回错误：%s\n" % (tool, msg))
            raise _ExecError()
        return (resp.get("result") or {}).get("structuredContent", {})
    sys.stderr.write("[FAIL] %s 返回不可解析\n" % tool)
    raise _ExecError()


def _flatten_rows(sc):
    """把 smartsheet structuredContent 的 records 展平为 [{列: 值}]（口径同 fetch_assets）。"""
    rows = []
    for rec in (sc or {}).get("records", []):
        row = {}
        for fv in rec.get("field_values", []):
            items = (fv.get("text_value") or {}).get("items", [])
            row[fv.get("field", "")] = items[0].get("text", "") if items else ""
        rows.append(row)
    return rows


def _read_back_all_pages(usage_file_id, report_sheet):
    """smartsheet.list_records 翻页读全（has_more → offset += limit，禁止凭首页下结论）。"""
    rows, offset = [], 0
    while True:
        sc = _tdoc_call(TDOC_LIST_TOOL,
                        {"file_id": usage_file_id, "sheet_id": report_sheet,
                         "offset": offset, "limit": TDOC_PAGE_LIMIT})
        rows.extend(_flatten_rows(sc))
        if not (sc or {}).get("has_more"):
            break
        offset += TDOC_PAGE_LIMIT
    return rows


def _exec_push(payload, loc, dry_run):
    """--exec 主流程：dry-run 打印脱敏摘要；否则写入 report 子表并翻页读回核对。

    成功（写入 + 读回命中本次周期）返回 0；读回未命中按写入失败返回 1（校验失败）；
    定位缺失 / 通道问题返回 2（用法错误或通道问题，由调用方统一捕获）。
    """
    record = payload["records"][0]
    fields = {fv["field"]: ((fv.get("text_value") or {}).get("items") or [{}])[0].get("text", "")
              for fv in record["field_values"]}
    if dry_run:
        # 脱敏摘要：service/tool/定位来源/记录条数/字段值；定位 ID 按保密铁律不回显
        print("[DRY-RUN] push --exec 调用摘要（未执行写入）")
        print("service/tool: %s %s（经包根 course_tdoc.py 通道；"
              "正式调用前以 tdoc_schema 实查参数定义为准）" % (TDOC_SERVICE, TDOC_ADD_TOOL))
        print("子表定位来源: courses.<course_id>.usage_file_id + usage_sheet.report"
              "（定位 ID 按保密铁律不回显）")
        print("记录条数: %d" % len(payload["records"]))
        print("字段摘要: " + "；".join("%s=%s" % (k, v) for k, v in fields.items()))
        print("[DRY-RUN] exit 0（--dry-run 不执行任何写入）")
        return 0

    add_args = {"file_id": loc["usage_file_id"], "sheet_id": loc["report_sheet"],
                "records": payload["records"]}
    _tdoc_call(TDOC_ADD_TOOL, add_args)
    # 写后回读不变量：翻页读全 report 子表，核对「周期」列含本次周期才算写成功
    rows = _read_back_all_pages(loc["usage_file_id"], loc["report_sheet"])
    period = fields.get("周期", "")
    hit = any((r.get("周期") or "").strip() == period for r in rows)
    if not hit:
        sys.stderr.write("[FAIL] 写后读回未命中本次周期（校验失败）——按写入失败处理，"
                         "先人工核对不要盲目重复写入\n")
        return 1
    _emit("OK", "已写入 report 子表并翻页读回核对通过：周期 %s 命中（全表 %d 行）"
          % (period, len(rows)))
    return 0


def _cmd_push(args):
    """push：缺省只生成本地落库载荷，不访问通道、不执行写入。

    --exec 一步直达：按载荷经包根 course_tdoc.py 通道直写 Usage report 子表
    （子表定位取 data_hub_config.json 的 courses.<course_id>.usage_file_id +
    usage_sheet.report；定位缺失 exit 2 不静默、不懒创建），写成功后按
    has_more/offset 翻页读回核对「周期」列含本次周期（写后回读不变量）。
    --dry-run 只打印脱敏调用摘要不执行写入（无凭据环境的验证入口）。
    既有两步路径（push 只出载荷 → course_tdoc.py make_records / add_records
    正常写路径落库）保持完全不变，--exec 仅为可选加速。
    """
    payload = build_report_payload(args.kind, args.period, args.md, args.csv,
                                   args.generated_at)
    if not getattr(args, "exec", False):
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    config_path = getattr(args, "config", None) or os.path.join(HERE, "data_hub_config.json")
    try:
        loc = _load_hub_entry(config_path, args.course)
        return _exec_push(payload, loc, bool(args.dry_run))
    except _InputError:
        return 2
    except _ExecError:
        return 2


class _InputError(Exception):
    """入参文件不可读 / 不是合法 JSON / 定位缺失——受控失败，不把 traceback 冒到教师面前。"""


class _ExecError(Exception):
    """一步直达通道失败（超时 / 不可启动 / 返回不可解析）——受控失败，不冒 traceback。"""


def _load_json_arg(path):
    """读入参 JSON；坏文件一律打印一行 [FAIL] 并抛 _InputError（调用方 return 2）。"""
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (ValueError, OSError):
        sys.stderr.write("[FAIL] 入参解析失败：%s\n"
                         % os.path.basename(str(path) or "入参文件"))
        raise _InputError()


def _cmd_weekly(args):
    try:
        return _weekly_impl(args)
    except _InputError:
        return 2


def _weekly_impl(args):
    usage = _load_json_arg(args.usage)
    roster = []
    if args.roster:
        reg = _load_json_arg(args.roster)
        if isinstance(reg, list):
            roster = [_row_get(r, "学号", "student_id") for r in reg]
        elif isinstance(reg, dict):
            roster = reg.get("ids") or reg.get("roster") or []
    cal = _load_json_arg(args.calendar) if args.calendar else None
    tc = _load_json_arg(args.term_config) if args.term_config else None
    md = build_weekly_report(usage, roster, cal, tc, args.kp_total, args.week)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(md + "\n")
        _emit("OK", "周报已写出: %s" % args.out)
    else:
        print(md)
    if args.csv:
        write_csv(args.csv, usage, cal)
        _emit("OK", "周报 CSV 已写出: %s" % args.csv)
    return 0


def _cmd_monthly(args):
    try:
        return _monthly_impl(args)
    except _InputError:
        return 2


def _monthly_impl(args):
    usage = _load_json_arg(args.usage)
    roster = []
    if args.roster:
        reg = _load_json_arg(args.roster)
        if isinstance(reg, list):
            roster = [_row_get(r, "学号", "student_id") for r in reg]
        elif isinstance(reg, dict):
            roster = reg.get("ids") or reg.get("roster") or []
    cal = _load_json_arg(args.calendar) if args.calendar else None
    tc = _load_json_arg(args.term_config) if args.term_config else None
    md = build_monthly_report(usage, roster, cal, tc, args.kp_total, args.month)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(md + "\n")
        _emit("OK", "月报已写出: %s" % args.out)
    else:
        print(md)
    if args.csv:
        write_csv(args.csv, usage, cal)
        _emit("OK", "月报 CSV 已写出: %s" % args.csv)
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


def main(argv):
    parser = argparse.ArgumentParser(description="课程伴学周/月学情报告（weekly / monthly / push）")
    parser.add_argument("--version", action="version",
                        version="course-companion %s" % _pkg_version())
    sub = parser.add_subparsers(dest="cmd")

    pw = sub.add_parser("weekly", help="生成周报")
    pw.add_argument("--usage", required=True, help="usage 表 JSON")
    pw.add_argument("--roster", help="名册 JSON（算在册人数）")
    pw.add_argument("--calendar", help="校历 JSON")
    pw.add_argument("--term-config", dest="term_config", help="学期参数 JSON")
    pw.add_argument("--kp-total", dest="kp_total", type=int, help="课程知识点总数")
    pw.add_argument("--week", help="指定教学周（缺省取最新有数据周）")
    pw.add_argument("--out", help="markdown 输出路径")
    pw.add_argument("--csv", help="CSV 输出路径")
    pw.set_defaults(func=_cmd_weekly)

    pm = sub.add_parser("monthly", help="生成月报")
    pm.add_argument("--usage", required=True, help="usage 表 JSON")
    pm.add_argument("--roster", help="名册 JSON")
    pm.add_argument("--calendar", help="校历 JSON")
    pm.add_argument("--term-config", dest="term_config", help="学期参数 JSON")
    pm.add_argument("--kp-total", dest="kp_total", type=int, help="课程知识点总数")
    pm.add_argument("--month", help="指定自然月 YYYY-MM")
    pm.add_argument("--out", help="markdown 输出路径")
    pm.add_argument("--csv", help="CSV 输出路径")
    pm.set_defaults(func=_cmd_monthly)

    pp = sub.add_parser("push",
                        help="报告存址落库：--exec 一步直达写入 report 子表；"
                             "缺省只生成本地落库载荷（不执行写入）")
    pp.add_argument("--kind", default="周报", choices=["周报", "月报"], help="报告类型")
    pp.add_argument("--period", required=True, help="周期标签（教学周或月份）")
    pp.add_argument("--md", help="markdown 存址")
    pp.add_argument("--csv", help="CSV 存址")
    pp.add_argument("--generated-at", dest="generated_at", help="生成时间（缺省取当前）")
    pp.add_argument("--exec", dest="exec", action="store_true",
                    help="一步直达：按载荷经 course_tdoc.py 通道写入 report 子表，"
                         "写后翻页读回核对（需 --course；定位缺失 exit 2 不静默）")
    pp.add_argument("--course", help="course_id（--exec 必填；定位取该课 usage_sheet.report）")
    pp.add_argument("--dry-run", dest="dry_run", action="store_true",
                    help="与 --exec 同用：只打印脱敏调用摘要，不执行写入")
    pp.add_argument("--config", help="data_hub_config.json 路径（缺省包内）")
    pp.set_defaults(func=_cmd_push)

    if not argv[1:]:
        parser.print_help(sys.stderr)
        return 2
    args = parser.parse_args(argv[1:])
    if not getattr(args, "func", None):
        parser.print_help(sys.stderr)
        return 2
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
