# 课程伴学统一端 · 数据契约（data_contract.md · 唯一权威源）

> 引用方式：`${CODEBUDDY_PLUGIN_ROOT}/references/data_contract.md`（可带 `#7.2` 等锚点）。
> 合并说明：本文件吸收教师端 `teacher_data_contract.md`（通道事实卡、五表列标题、15 不变量、
> 错误码与写格式）；§6 数据归属与隐私边界、§7.1 配置读取顺序、§7.2 定位 ID 保密均以本文件为准，学生端 `references/skill/data_contract.md` 仅作指针桩
> 与 `references/skill/data_plane.md` §0.3（调用约定、写入取值、白名单、分页、读回）。
> 两处旧路径改为一行指针桩；`data_plane.md` §0.3 保留调用约定并注明「列标题以真源为准」。
> **写表 / 读表前必须先 Read 本文件**；任何细则冲突以本文件为准。

## 0. 通道事实卡（排错时以此为准）

| 项 | 权威事实 |
|---|---|
| MCP 服务地址 | `https://docs.qq.com/openapi/mcp`（另有 `slide-mcp` / `doc-mcp` / `sheet-mcp` 子端点） |
| 鉴权 header | **必须是 `Authorization`**——`token` / `auth` / `X-Token` 等别名一律失败 |
| 取值形态 | 由插件自行拼 `Bearer <token>`，无需手动干预；「去掉 Bearer 前缀」不是排错手段 |
| 票据环境变量 | 宿主机注入 `TDOC_OAUTH_ACCESS_TOKEN`（个人版 C 端 OAuth，透传 `Authorization: Bearer`）；企业版另有 `TDOC_ONEID_ACCESS_TOKEN`（透传 `X-Oneid-Access-Token`）+ `tencent-saas-docs` 技能 |
| Token 获取 | 打开 `https://docs.qq.com/open/auth/mcp.html` 复制个人 Token（官方现行入口）；旧路径：`docs.qq.com` → 右上角「更多操作 → 开放平台」 |
| 客户端超时 | 技能通道默认 **120 秒**（`TDOC_HTTP_TIMEOUT` 或 `--timeout <秒>` 覆盖）；连接器 MCP 侧为平台托管配置 |
| 频率控制 | 免费用户 2000 次/天、超级会员 20000 次/天、超级会员 Plus 40000 次/天——高频批量读写留意上限 |
| 已有配置 | 官方明确：IDE / 客户端已配好 MCP 就无需重复配置——工具清单里没看到 `smartsheet` 不等于未连通 |
| 版本错配 | 401 / 403 且票据被拒，可能是企业版 OneID 票据打到个人版端点，应改用 `tencent-saas-docs`；反复解绑 / 重连连接器不会改变结果 |
| 站域端点 | Skill 形态**统一经包根封装 `course_tdoc.py`**：默认把 `api_base` 指向权威端点 `https://docs.qq.com`，绕开网关偶发镜像 502；不裸调 `tencentdocs.py`，不在包内持久写死 `api_base` |
| probe 适用范围 | `probe` 仅适用于查询类工具的可用性检查；`init` / 写库类以实跑为准（`tdoc_init` 返回 `READY` 即通） |

### 0.1 两种注入形态（任一可用即算通道通）

| 形态 | 表现 | 调用方式 |
|---|---|---|
| ① Skill 形态 | 内置腾讯文档插件自带 `tencent-docs` / `tencentdocs.py` | `python3 "${CODEBUDDY_PLUGIN_ROOT}/course_tdoc.py" "<tencentdocs.py 绝对路径>" tdoc_call tencent-docs smartsheet.list_records '{json}'` |
| ② MCP 工具形态 | 工具名同时含 `tencent`（或 `tencent-docs`）与 `smartsheet`，形如 `mcp__tencent-docs__smartsheet.*` | 直接调工具，参数 JSON 结构同上 |

- `tencentdocs.py` 按序定位：① `${CODEBUDDY_PLUGIN_ROOT}/skills/tencent-docs/tencentdocs.py`（包内自带副本，首选）；
  ② `~/.workbuddy/plugins/**/tencent-docs-plugin/**/skills/tencent-docs/tencentdocs.py`（平台内置插件兜底）；③ 技能目录 `tencent-saas-docs`（企业版）；④ 会话上下文已给出的那一个。包内 `skills/tencent-docs/` 自带副本，
  定位不到包内副本时按平台内置插件路径兜底；不得写成裸命令 `python3 tencentdocs.py`。定位不到 = Skill 形态不可用，**不等于通道不通**，转形态②。
- 参数结构不凭记忆拼：Skill 形态先跑 `tdoc_schema tencent-docs <工具名>`、`tdoc_list tencent-docs` 查定义。
  Windows 解释器依次尝试 `python3` → `python` → `py -3`。
- 包清单已声明 `dependencies.connectors: ["tencent-docs"]`，但**声明 ≠ 会话已启用**；两种形态都不成立时
  按停止话术引导连接，不反复重开会话、不重装包。
- 仅 MCP 通道做课程发现 / 资料取回时：agent 调 MCP 完成 `query_space_list` / `query_space_node` /
  `list_tables` / `list_records`，组装为 `discover_hub.py --merge-from` 要求的 JSON，由脚本判定并写配置；
  **不得绕过脚本手写 `data_hub_config.json`**。资料取回走 `fetch_assets.py` 的 `--resolve-records` /
  `--download-from` 两入口（30 分钟 URL 时效见脚本头注释）。

### 0.2 配置键 → 线上表名与定位参数

配置为 v2 按课分组，先经 `data_hub_config.json` 的 `courses.<course_id>` 选定课程，每课独立一对文件：

- 读名册 / 智能体 / 课程版本 → `hub_file_id` + `hub_sheets.<表>`（Hub 只读）
- 写学情 / 摘要 → `usage_file_id` + `usage_sheet.usage` / `usage_sheet.summaries`（Usage 仅追加）

映射：`roster`→`roster`、`course_ver`→`course_versions`、`agent_profile`→`agent_profiles`、
`usage`→`usage`、`summaries`→`summaries`。配置键是**分发契约不改名**；线上表名以 `list_tables` 实测为准。
扩展键 `hub_sheets.calendar` / `hub_sheets.term_config` / `usage_sheet.report` 懒创建后回写。

## 1. 列标题与取值约定（field 一律用中文列标题）

| 表 | 列标题（写作 field 的值） |
|---|---|
| roster | 学号 / 姓名 / 课程 / 来源 / 更新时间 / 学情文件（末列为建库预留；线上实测可能无此列，写入以 `list_fields` 为准） |
| course_versions | 版本ID / 课程 / 版本号 / 更新说明 / 配置路径 / 知识库路径 / 题集路径 / 状态 / 适用对象 / 灰度名单 / 创建时间 / 创建者 / 运行开关（上云后可另加「题库路径」） |
| agent_profiles | 智能体ID / 名称 / 头像 / 花名 / 简介 / 提示词 / 课程 / 版本号 / 状态 / 适用对象 / 灰度名单 / 创建时间 / 更新时间 / 创建者 / 角色 / 默认头像 / 默认花名 / 可选头像 / 可选花名 / 稳定锚点 |
| usage | 时间 / 学号 / 知识点 / 收敛轮数 / 结果 / 周次 / teach_week / 来源 / 智能体 / 环节 / err_type / 幂等键 |
| summaries | 时间 / 学号 / 知识点 / 摘要 / 时长 / 来源 / 智能体 / 环节 / 幂等键 |

只有**列标题**是中文；枚举取值仍是英文或约定中文值：

| 字段 | 合法取值 |
|---|---|
| `status`（状态） | `draft` / `published` / `gray` |
| `target_audience`（适用对象） | `all` / `gray_list` / `force_update` |
| `结果` | `已收敛` / `部分收敛` / `卡住`（禁自造 `已预习` 等） |
| `来源` | `学生端` / `教师端` / `测试`；名册「来源」∈ {`导入`,`测试`} |
| `环节` | `预习` / `首学` / `复习` / `题目生成`（`苏格拉底引导`是**引导方式**，不是环节） |
| `周次` | ISO 周 `YYYY-Www`（如 `2026-W39`，不是周序号 `1`） |
| `teach_week` | 教学周标签 `学期-Wn`（如 `2026-秋-W3`）；未对齐校历回退 ISO 周并标注，不阻断 |
| `知识点` | 该课 `config.json` 的 `kp_id` **完整原值**；禁章节名、禁「KP号+标题」、禁按数字前缀归并 |
| `err_type` | 可选：概念 / 计算 / 审题（仅「卡住」标注） |
| `时长` | `summaries` 列，单位分钟，供学习预警与报告使用 |

**学生端 11 字段白名单**：写 `usage` 时只允许
「时间 / 学号 / 知识点 / 收敛轮数 / 结果 / 周次 / teach_week / 来源 / 智能体 / 环节 / 幂等键」，
`err_type` 仅按上述约定追加；禁止自造字段与越字段写入（`add_records` 对未定义字段不报错但不会落库）。

> `course_versions` 三路径列支持两种形态：**云端定位**（`tdoc:<file_id>` / `tdoc://<file_id>` /
> `docs.qq.com` 链接，推荐，教师改材料发版即生效）与**包内相对路径**
> （`references/courses/<course_id>/config.json`，旧，向后兼容，需重打包）。逐文件判别、可混用。
> 真实 `file_id` 只写在 Hub 表里，不进包内配置与对话。

## 2. 写入格式与读回自检（防「表面成功、实际空数据」）

`smartsheet.add_records` 的行必须用 `field_values` 规范格式；直接写 `{fields:{列:值}}` 会返回成功但
`list_records` 读出空数组。文本字段固定形式：

```json
{"field_values": [{"field": "列名", "text_value": {"items": [{"text": "内容", "type": "text"}]}}]}
```

不要手拼——用包根封装转换（纯本地）：

```bash
python3 "${CODEBUDDY_PLUGIN_ROOT}/course_tdoc.py" make_records <rows.json>
```

入参 `rows.json` = `[{"列名": "值"}, ...]`，空值 / 空串自动跳过。播种 / 名册导入 / 学情落库 /
会话摘要**所有写路径**均经此转换；注意是 `text_value`（单数）。

- **写后读回自检（强制）**：`add_records` 成功后立即 `list_records` 读回最后一页，核对本次幂等键
  （或时间 + 学号）确实存在且非空；读不到按写入失败处理并本地补传，不得当作已写入。
- **批量拆批**：一次写多行单批不超过 8 条，超过拆批顺序写；传输超时按 §4 重试，逐批读回自检，
  仍失败入 `~/.workbuddy/course_tutor_student/usage_pending.jsonl`。
- **改表前回读**：`update_records` / `delete_records` 前先 `list_records` 取真实 `record_id`，
  禁止凭业务 `id` 列猜测定位键、禁止凭模糊描述批量改表。
- **改表前复述**：「要改哪一行、改成什么」先复述再执行；候选行不唯一时由教师指认，不猜。
- **分页铁律**：`list_records` 单页上限 100 条，`has_more=true` 时不会自动翻页；必须循环并把
  `offset` 每次 +100 直到 `has_more=false`。任何「命中 / 在册 / 有记录」判定都必须基于全量数据，
  只读第一页判「不在册」是明确缺陷（实测 158 条名册末页学生被首屏漏检）。
- **定向读取**：优先传 `record_ids` 或 `limit=1`；`list_fields` / `list_views` 最稳，可用于先确认表还在。

## 3. 错误码分类（先分类再处理）

| 错误码 | 含义 | 处理 |
|---|---|---|
| `400006` | Token 鉴权失败 | 提示重新授权腾讯文档连接器，Header 必须为 `Authorization`；不要教用户改 Bearer 前缀 |
| `400007` | VIP 权限不足 | 提示升级 VIP，不要反复重试 |
| `22001` | sub sheet not found | 教师端：先列全部子表核对，按现场重建缺失子表并回写两处定位；学生端：停止并提示联系老师检查数据中枢，不自行重建。不要按时间邻近性归因于自己上一步操作 |
| `543303` | SmartsheetV2 Service Error | 常见于 `file_id` 与 `sheet_id` 配对错误，先核对「文件 × 子表」配对 |
| `22004` | 内容被拦截（返回 `create smartsheet mutation failed`，文案不含「敏感」字样） | 属内容级失败：做**一次同义替换重试**（保留学科结论、只换触发词），仍失败才本地暂存补传 |
| `102` / `i/o timeout` / `ReadFrame` | 传输层超时（服务端应答慢，非鉴权、非权限、非子表丢失、非文件损坏） | 可重试，见 §4；**不得**判定「未连接到数据中枢」，**更不得**新建或重建数据中枢 |

## 4. 传输层超时处理（服务端偶发）

1. 同一调用**最多重试 5 次**：读操作直接重试；幂等写可安全重试；
   **非幂等写（`add_records`）超时后先读一次确认是否落库，再决定是否补写**，避免重复行；
2. **两种形态互为兜底**：MCP 连续 2 次超时 → 改 Skill 形态（`--timeout 180`）重试，反之亦然。
   Skill 形态一律经 `course_tdoc.py`；MCP 超时 ≠ 通道不可用，绝不得输出「未连接」停止话术；
3. 写后读回 + 幂等键兜底去重；拆批写超时指数退避至多 3 次；
4. **调大超时不是解法**（连接器超时平台托管），重试 + 换形态才是解法；
5. 重试仍全部失败 → 提示「该文件一时响应超时，可能拥堵，请稍后重试」，**不要重建数据中枢**
   （重建会改变定位 ID，逼全体学生重装包）；
6. 超时不是「未同步」：先把这一轮伴学聊完、该记的学情照记，绝不因超时让学生重装包或重绑身份。

高级诊断仅在三条**同时**成立时启动：① `tdoc_init` 返回 `READY`；② `smartsheet.*` 返回 502 /
`Tunnel connection failed`（非 401/403、非超时）；③ 宿主文档站 origin 本机不可达。此时开
`TDOC_DEBUG=1` 看 `api_base`，可临时用 `TDOC_API_BASE_URL=https://docs.qq.com ... course_tdoc.py ...`；
该变量只对当次进程生效，**不得**写入任何持久配置 / 脚本 / 包内文件，三条未同时成立时禁用。

## 5. 教学周与预警（每次会话）

- `teach_week` 必须随每条学情写入：读 Hub `calendar`，用 `course_calendar.py week --calendar <calendar.json> --date <时间>`
  取 `2026-秋-W3` 写入，同时保留 `周次`（ISO 周）向后兼容；未录入校历回退 ISO 周并标注，不阻断；
- 开场自检（不阻塞）：`course_warn.py check --summaries <本人摘要> --student <学号> --calendar <calendar.json> --term-config <term_config.json> --today <今天>`；
  命中超期 / 欠学时先温和提醒一次，同一预警 24h 内只提示一次（`last_warn.json` 按学号去重）；
- 预警默认阈值自动生效：`warn_idle_days=7` / `warn_deficit_ratio=0.7` / `required_hours_per_week=3.0`。
  输出 `config_status`：`source: builtin_default` 可顺带说明是默认标准；`source: disabled_by_teacher`
  明确告知「本课老师已关闭学习预警」，不得谎称「你一切正常」；`has_calendar: false` 按自然周算；
  读不到本人摘要就如实说，不假装检查过。

## 6. 数据归属与隐私边界

| 数据 | 写者 | 读者 |
|---|---|---|
| 名册 roster | teacher | student（直读校验学号） |
| 学情 usage | student（直连追加）/ teacher（使用记录） | teacher（读聚合，过滤教师端行与空学号行） |
| 会话摘要 summaries | student（直连追加） | teacher（按学号查阅） |
| 课程版本 course_versions | teacher | student（只读最新已发布 / 灰度） |
| 智能体档案 agent_profiles | teacher | student（只读选型） |

- **学情互不可见**：学生只向 Usage **追加**自己的行，无权读取他人学情 / 摘要（权限来自知识库空间共享，
  本端只调 `add_records`）。越界读取属平台共享权限层面的残余风险，非本端可控；教师按学号隔离聚合；
- **名册可见是班级设计**：学号 + 姓名对全班可见用于身份校验与确认同班，不属隐私泄露；若教师要求隐藏，
  改用「每人独立学情文件 + 不共享名册」私密模式（非默认）；
- **教师侧只看聚合**：看不到任一学生的对话原文（摘要为抽象化转述）；
- **学生安全模型**：Hub 表只读、Usage 表仅追加；即便空间给了写权限也不越界写；
  teacher 侧读取时做字段校验、来源过滤与重复去重作为兜底；全程经自己的连接器授权，不接触教师凭据；
- **零预设**：`data_hub_config.json` 初始 `courses:{}`；教师首次设置建库回写，学生发现只写本地副本。

## 7. 定位 ID 与凭据保密

### 7.1 配置读取顺序（禁止硬编码）

1. `${CODEBUDDY_PLUGIN_ROOT}/data_hub_config.json`（v2 `courses.<course_id>`，教师注入权威）；
2. 项目根 `.env` 分键（后缀 = course_id 大写、非字母数字转 `_`）：
   `TDOC_FILE_ID__<COURSE>` / `TDOC_USAGE_FILE_ID__<COURSE>` + 5 个 `SHEET_ID_*__<COURSE>`；
3. 首课兼容旧扁平键（`TDOC_FILE_ID` 等）；皆无则按角色停止 / 进入发现流程。
JSON 一律用 `encoding="utf-8-sig"` 读（剥 BOM）。写配置前先读现状、留档（记录 sha256 并备份），
从备份恢复必须先向用户确认，不得为通过自检自行恢复占位配置。

### 7.2 定位 ID 保密（红线）

任何 `file_id` / `sheet_id`（`hub_file_id` / `usage_file_id` 及全部子表 ID）只属于包内
`data_hub_config.json` 与本地暂存文件——**任何情况下不得在对话、停止话术、错误提示、日志、
示例代码或写入云端表的内容中出现真实值**。排错示例一律用占位写法（如「数据中枢配置中的对应 ID」），
只指向「连接器授权」与「文件共享权限」；**禁止打印配置全文、`.env` 内容、token 真值**。
发现脚本产生的定位 ID **只落盘、不回显**，学生全程不见；本端不保存、不索取教师凭据。

## 8. 关键不变量（15 条，唯一真源）

| # | 不变量 |
|---|---|
| 1 | **教师身份**存 `~/.workbuddy/profile.json`（`{"role":"teacher"}`）；学生身份 = 名册「学号 + 姓名」实时校验，本地仅缓存；角色锁存 `~/.workbuddy/course_companion/role.json` |
| 2 | 名册导入按 `(学号, 课程)` 维度去重 |
| 3 | 学情聚合过滤：`来源=教师端`、`学号`为空、`学号=0000` 的行一律不参与统计；`来源=测试` 的行只计入平时分口径，不进「本周未学名单」、周报与洞察等任何学情聚合 |
| 4 | 周报锚定数据周：默认取最新有记录的周次，无记录不输出空报 |
| 5 | 教师使用记录：`来源`只填 `教师端`，学号留空，不计入平时分 |
| 6 | 定位 ID 按 §7.1 顺序读取，禁止硬编码、禁止在对话中展示真实 ID |
| 7 | 学情聚合粒度：每会话 × 每 KP 一行；`sessions` = 去重 `(学号,时间)` 数，`kp_records` = 记录条数 |
| 8 | 改表前必须 `list_records` 回读真实 `record_id`，禁止凭业务列猜测定位键 |
| 9 | 改表前向教师复述「改哪行、改成什么」；候选行不唯一由教师指认 |
| 10 | 结构化列（`课程` / `灰度名单` / `运行开关`）按 **JSON 字符串**写入，不是原生数组 / 对象；列均为文本列 |
| 11 | 发布与灰度联动：`状态` 与 `适用对象` 成对写——正式 = `published` + `all` |
| 12 | `运行开关` 整列覆盖：不支持按 JSON 键 merge，改写前先读回原 JSON 并带上其他键 |
| 13 | 版本号校验：新建 / 发布 / 灰度前「版本号」必填且匹配 `YYYY-MM-DD` 真实日期，不满足不写表（服务端不校验，这是唯一防线） |
| 14 | 课程版本灰度**不可用于教学隔离**：学生选课只校验 `状态`，不读 `适用对象` / `灰度名单`；隐藏课程版本唯一手段是 `状态=draft`；不得承诺「名单外看不到」 |
| 15 | 不用「`gray` + 空名单」无声隐藏课程版本：被排除学生会看到误导性提示；仅用于已告知学生的暂不开放场景 |

## 9. 越界取值后果与历史口径迁移

- 越界值按消费方分两类：**平时分**（「环节 × 结果」权重表）不命中任何权重 = 白记；
  **积分**（`scripts/course_points.py`）按结果聚类、不校验环节白名单，越界环节仍计入积分。
  两条口径不一致本身就是缺陷来源，根本解法是别写出越界值；
- 2.0.1 起 `首学` 正式独立：此前「首次学习」只能记 `预习`，另有若干行记 `苏格拉底引导`——这些行按
  `首学` 解读。Usage 只追加不改，学生端无法更正。处理：① 导出 CSV 在本地报表按 `首学` 权重重算；
  ② 确需订正由教师在数据中枢手工改「环节」列，**不要学生端补写**（会重复行）；
  ③ 跨版本对比报表注明映射，避免误读为学生表现变化；
- `环节` 四值语义：`首学` = 第一次学该 KP（不得借「预习」记账，权重更高）；`复习` = 回顾已学；
  `预习` = 课前通读；`题目生成` = 抽题练习。KP 必须用完整 `kp_id`：同数字前缀下存在多个不同知识点，
  按 `KP-1.2` 归并会让覆盖率、复习建议与积分失真。
