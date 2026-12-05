---
name: tencent-docs
description: 腾讯文档数据通道技能：本技能是 course-companion 包内数据通道技能，为 agents/course-companion.md 的「Skill 形态」提供执行体；当需要读写腾讯文档智能表格（smartsheet）数据中枢、做课程发现与学情读写时，经包根封装 course_tdoc.py 调用本目录 tencentdocs.py 执行。触发词：腾讯文档、智能表格、数据中枢、学情、smartsheet。
description_zh: 腾讯文档数据通道技能：为 course-companion 包内「Skill 形态」提供执行体，经包根封装 course_tdoc.py 调用本目录 tencentdocs.py 读写腾讯文档智能表格数据中枢。
description_en: "Tencent Docs data-channel skill: provides the executor for the \"Skill mode\" of the course-companion package, invoked through the package-root wrapper course_tdoc.py to read and write Tencent Docs smartsheet data hubs."
display_name: 腾讯文档数据通道
display_name_en: Tencent Docs Data Channel
version: 3.0.2
author: Xing Bu
---

# 腾讯文档数据通道（tencent-docs · course-companion 包内技能）

## 定位

本技能是 course-companion 包内**数据通道技能**，为 `agents/course-companion.md` 的
「Skill 形态」提供执行体。能力面**仅限腾讯文档智能表格（smartsheet）读写数据中枢**。

## 执行方式

- **一律经包根封装 `course_tdoc.py` 调用本目录 `tencentdocs.py`**，不裸调 `tencentdocs.py`：
  - `python3 "${CODEBUDDY_PLUGIN_ROOT}/course_tdoc.py" "<tencentdocs.py 绝对路径>" tdoc_init`（环境自检，输出 `READY` 即就绪）；
  - `python3 "${CODEBUDDY_PLUGIN_ROOT}/course_tdoc.py" "<tencentdocs.py 绝对路径>" tdoc_call tencent-docs <工具名> '{json}'`（读写调用）；
  - `python3 "${CODEBUDDY_PLUGIN_ROOT}/course_tdoc.py" "<tencentdocs.py 绝对路径>" tdoc_schema tencent-docs <工具名>`（查参数定义）；
  - `python3 "${CODEBUDDY_PLUGIN_ROOT}/course_tdoc.py" "<tencentdocs.py 绝对路径>" tdoc_list tencent-docs`（查工具清单）。
- 参数结构**绝不凭记忆拼**：先 `tdoc_schema` / `tdoc_list` 查定义，再按返回的字段名 / 类型 / 必填项构造 `json_args`。
- Windows 解释器依次尝试 `python3` → `python` → `py -3`。
- 封装默认把请求指向腾讯文档权威端点 `https://docs.qq.com`，绕开网关偶发失效镜像的 502。

## 能力面

仅 smartsheet 读写数据中枢（课程发现、学情读写、资料定位等）。超出 smartsheet 能力面的
诉求不属于本技能范围，转 MCP 工具形态或其他通道判定。

## 凭据与隐私

- **凭据由宿主腾讯文档连接器注入**，本技能**不落盘、不存任何票据**；
- `file_id` / `sheet_id` 等定位信息**只落盘不回显**：写进本地数据中枢配置
  （`data_hub_config.json`），不得出现在对话回复、日志或报错信息里。

## 副本定位兜底

优先用包内副本 `${CODEBUDDY_PLUGIN_ROOT}/skills/tencent-docs/tencentdocs.py`；
定位不到包内副本时，按平台内置插件路径兜底（完整定位顺序见包内
`references/skill/data_plane.md`）：`~/.workbuddy/plugins/**/tencent-docs-plugin/**/skills/tencent-docs/tencentdocs.py`。
