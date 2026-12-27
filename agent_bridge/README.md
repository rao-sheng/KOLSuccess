# agent_bridge 离线检查工具

第 3 题使用 Python 3.10+ 标准库和 `unittest`，实测环境为 Windows、PowerShell、Python 3.12.9。无需安装依赖、配置凭据或连接外部系统。

## 运行与复核

从仓库根目录执行。加 `-B` 可避免生成字节码缓存。

```powershell
python -B -m unittest discover -s agent_bridge
python -B -m unittest agent_bridge/test_agent_bridge.py
python -B agent_bridge/agent_bridge.py
```

脚本默认读取同目录下的 `fixtures/fixtures.json`。一次运行会覆盖根目录和 `agent_bridge/` 下的 `report.md`、`errors.log`，两份使用相同的 UTF-8 字节。可用 `--fixture 文件路径 --output-dir 输出根目录` 在其他目录验证副本。单行问题记录后继续，处理完成返回 0。整份文件无法读取、无法解析或缺少必需的顶层结构时返回 2，仅写中止说明和脱敏错误。输出写入失败返回 1。

以下命令可独立复查两次运行以及两套文件是否一致。

```powershell
python -B agent_bridge/agent_bridge.py
$report1 = [IO.File]::ReadAllBytes((Resolve-Path .\report.md))
$log1 = [IO.File]::ReadAllBytes((Resolve-Path .\errors.log))
python -B agent_bridge/agent_bridge.py
$report2 = [IO.File]::ReadAllBytes((Resolve-Path .\report.md))
$log2 = [IO.File]::ReadAllBytes((Resolve-Path .\errors.log))
[Linq.Enumerable]::SequenceEqual($report1, $report2)
[Linq.Enumerable]::SequenceEqual($log1, $log2)
[Linq.Enumerable]::SequenceEqual($report2, [IO.File]::ReadAllBytes((Resolve-Path .\agent_bridge\report.md)))
[Linq.Enumerable]::SequenceEqual($log2, [IO.File]::ReadAllBytes((Resolve-Path .\agent_bridge\errors.log)))
```

## 本地输入及模拟范围

| fixture 字段 | 含义 |
|---|---|
| `checkedAt` | 带时区的固定检查时间。用于判断到期、计算 HTTP 日期退避和生成报告，统一转 UTC。 |
| `creators` | 筛选记录。默认 TikTok、Global、all、pro，严格检查 `hasContact is True`。数值区间含两端，关键词按名称忽略大小写匹配子串，同时应用其他条件。按 `creatorId` 字符串稳定升序。 |
| `emails`、`projects` | 模拟服务端按 ID 查邮箱及按项目查 `expiresAt`、`history`。示例使用虚构域名。邮箱值为空或格式无效时跳过，缺键时记录权威数据缺失。历史表中没有该 ID 表示无历史邀请。 |
| `threads` | 线程内 `deliverables` 为交付物 ID 列表，`negotiationItems` 为报价项。仅检查输入契约、交付物引用和两列表长度，不生成报价、不提交议价。 |
| `requests` | 每条包含 `tool`、`params`。与 params 同级的 `paid`、`authorized` 和 `http` 是可信本地场景配置，禁止作为工具参数传入。设置 `http` 后该请求每次调用都模拟相同错误。 |
| `invitationResults` | 独立的投递结果样本，与本轮生成的计划无因果关系。此数组和 `requests` 支持对象或单条 JSON 字符串，便于独立验证损坏记录。报告索引从 1 开始。 |

`call_tool(tool_name, params)` 只允许第 2 题的三个受控工具。测试通过 `run_workflow(data, tool=..., wait=...)` 注入 mock。未来替换点在 `call_tool` 的参数校验后，HTTPS 适配器应只返回受控数据，将错误归一为 `HttpError`，丢弃上游正文。当前不执行生产鉴权、配额预扣、数据库操作、邮件投递或支付。

邀请函数接收达人 ID 列表及可信项目快照。原始行数超过 1000 直接拒绝。依次判断请求内重复、项目到期、邮箱有效性、同项目历史和邮箱重复。邮箱去除首尾空白后做简单格式检查，忽略大小写比较。检查时间达到截止时刻即算过期。超过 200 个可邀请邮箱时，全部候选行标记为 `blocked/batch_limit_exceeded`，其余行保留原因。未超限的候选仅为 `planned`，正式操作须在原平台由人确认。

历史取自 `projects[projectId].history[creatorId]`，不按达人 ID 关联独立的 `invitationResults`。支持状态字符串和含 status、reason 的对象。queued/sent 均判历史重复。failed/drain_budget_exceeded 阻止新计划，标为 `history_pending_retry`，仅可等待服务端 Worker 重试或查询原任务。仅有 failed 或原因不明时同样阻止，标为 `history_retry_unknown`，需要核查。两者均不计入可邀请邮箱数。

普通筛选默认 `paid=false`。付费筛选在首次调用前检查 `authorized is True`，缺少明确授权则归入需人确认，工具调用次数为零。工具参数不能指定授权、付费属性或积分余额。仅明确授权的同一筛选查询在 429 后按 Retry-After 模拟退避，保持原参数，最多额外两次且累计不超过 60 秒。缺失、非法或超预算即停止。401、403、超时和连接异常均不自动重试。离线等待只推进模拟时间。真实品牌身份、资源归属、可读范围及扣费须由受控服务端判定，不能信任用户传来的授权标记。

报告按对象分类。筛选仅统计可安全展示的非空 ID，异常行使用从 1 开始的返回行号，收到 ID 不能证明已核验联系方式。T001 只是数量对齐，可继续复核，完整议价草稿仍须人工确认。若需对同批记录给出单一结论，按越权拒绝 > 成本受限 > 需补信息 > 需人确认 > 可推进取最高优先级，不改变逐行判断。

## 如何判断一条结果能否继续处理

输入不符合工具契约（如 `creatorIds` 含 null）时拒绝整个请求，不调用工具，其他独立请求继续。契约通过后，无邮箱、重复和历史异常逐行判断。外层 JSON 有效时，损坏的单条记录可以隔离。整份 JSON 无法解析时没有可信的记录边界，按前述退出码 2 处理。

Bridge 先比对请求和返回的行数、顺序及 ID，再检查候选数量。无法一一对应、超过 200 行 planned、同时返回整批超限和 planned 时阻断整批。重复标记与请求矛盾时，只隔离相关达人。计划中的 sent、queued 或投递重试原因不能作为实际投递证据。Bridge 不从 ID 推断邮箱关系，仍由服务端解析邮箱和去重。

| 证据 | 对应含义 |
|---|---|
| `unknown/missing_field`、`unknown/unknown_result`、`unknown/json_parse_error` | 投递记录缺状态、状态未识别或单条 JSON 损坏。需核查，不能断言投递失败 |
| `failed/missing_field` | 如 P001/C007，计划工具明确报告本行处理失败，不代表尝试过发送 |
| `failed/drain_budget_exceeded` | 如投递记录 C004，本轮未完成投递，由服务端 Worker 重试原任务 |
| `blocked` | 当前操作受阻。包括历史任务待重试、整批校验冲突、授权不足和限流停止等情况 |

结构化结果在 `run_workflow(...).entries` 中。category 指明下一步，blockers 说明仍受限的操作。例如 P003/C001 和投递记录 C004 均可继续查询，但不能新建邀请。正常筛选成功时 blockers 为空。本地规则分类的 confidence 固定为 1.0，不代表投递成功率。Markdown 只展示对象、分类、证据和建议。

实际接入还需使用真实时钟、等待函数和受控网关的授权上下文。不能把 fixture 的 paid、authorized 当成生产授权，也不能在外层叠加 429 重试。

## 本人离线复验（2026-12-27）

本次修订和回归测试由 Codex 辅助完成。本人在 PowerShell 中运行了上述两个测试入口。目录发现模式输出 `Ran 35 tests in 0.111s`，指定文件运行输出 `Ran 35 tests in 0.109s`，均为 `OK`。两个入口运行的是同一组测试，包含原有 27 项和新增 8 项。新增测试覆盖状态证据、阻塞原因、计划返回校验与非法请求隔离。

默认 CLI 连跑两次，每次标准输出均为

```text
entries=29 errors=8 copies=2
```

本人使用 `Get-FileHash` 比较两次运行及根、子目录的报告和日志，四项比较均为 `True`。上方也提供了逐字节复核命令。

29 条报告记录含筛选汇总、逐对象证据、请求 10 的首次付费拦截和请求 11 的两条 P003 历史阻断。8 条日志来自样例中的两处字段缺失、一处议价数量不齐、两次 429、各一次 401 和 403，以及一条损坏的 JSON 字符串。429 样例首次模拟等待 35 秒，再等 35 秒会超过 60 秒预算，因此停止。损坏行之后的 C005 仍被处理。

对照默认 fixture 的 `invitationResults` 第 4 条，核对了 C004 的对象、状态、原因与下一步。报告原行如下。

```text
| invitationResults[4]/C004 | 可推进 | fixture / failed / drain_budget_exceeded / 本轮未完成投递，需由服务端 Worker 重试原任务。 | 等待并查询，不重新创建邀请。 |
```

另核对了 C001 仅入队、C002 跳过、C003 重复，只有带 `sent` 证据的 C005 写作“已发送”。上述结果均来自本地模拟数据，未验证真实平台投递。

### 本次修订前后对照

先在旧代码上运行默认 fixture 和额外 mock，再用相同输入复测。以下只列与本次修改有关的结果。

| 检查输入 | 修订前 | 原因及复测结果 |
|---|---|---|
| 投递记录 C006、损坏的第 6 条、另注入无法识别的状态 | 三条均标 failed | 通用错误路径混淆了数据异常与业务失败。现均为 unknown，原因分别为 missing_field、json_parse_error、unknown_result。后续正常行仍处理 |
| P003/C001 和投递记录 C004 | 两条 blockers 均为 `[]` | 旧逻辑按分类清空阻塞项。改为按业务限制填写，现均提示原任务待重试、不能另建邀请 |
| 同一 ID 两次 planned，另测 201 个不同 ID 全部 planned | 分别展示了 2 条和 201 条正常计划 | 原先只逐行识别状态。现前者两行均为 unknown/plan_duplicate_conflict，后者整批 blocked/plan_limit_conflict，200 条合法候选仍可展示 |
| 请求 A、B，返回 A、X 或只返回 A | 前者仍展示 A 为 planned，后者已拒绝但原因笼统 | 改为展示前校验对应关系，两组都只返回 blocked/plan_mapping_mismatch |
| 计划返回 sent、queued、planned | 前两行被拒绝但标 failed，第三行保留 | 现为 unknown、unknown、planned，无虚假发送结论 |

另用 PowerShell 自带的 `Test-Json` 对照答卷 Schema，11 组 fixture 参数、29 条实际结构化结果及两个边界示例的期望输出均通过。场景描述不能直接当工具参数，自定义邮箱字段被拒绝。该检查只用于验收，不增加运行依赖。

## 上一轮缺陷复现与回归（历史记录）

修改前后均在内存中使用同一组输入，通过 `call_tool` 和 `run_workflow` 加 mock 复测。下表记录实际观察到的状态、调用次数和输出片段。新增 8 个测试全部通过。

| 复现输入 | 修改前 | 排查及修改 | 修改后 |
|---|---|---|---|
| P001/C001 的 history 分别设为字符串 `failed`、对象 `{"status":"failed","reason":"drain_budget_exceeded"}`、对象 `{"status":"queued"}` | 依次为 `planned`、`failed/unknown_result`、`failed/unknown_result` | 旧判断只比较状态字符串且放行 failed。现在解析同项目的状态和原因，在邮箱去重前拦截 | 依次为 `blocked/history_retry_unknown`、`blocked/history_pending_retry`、`duplicate/history_duplicate`。另测 C004 在 P003 无历史，不因其他项目或独立结果而被阻断 |
| 空筛选条件，可信上下文 `paid=true`、`authorized=false`，mock 可返回 C001 | 调用 1 次，输出“可推进”“筛选命中 1 条。” | 旧授权条件只约束重试。现于首次调用前检查付费授权，拒绝参数覆盖 | 调用 0 次，输出“需人确认”“本次付费筛选缺少明确授权，未调用工具。” |
| 筛选 mock 返回 `["C001",null,"C003"]` | “筛选命中 3 条。”，只输出 C001，日志为 `requests[1]/screen_creators invalid_field` | 原先先取列表长度，单行异常跳出整条请求。改为逐行校验、按有效项计数，证据只描述工具返回的标识 | “筛选返回有效标识 2 条。已隔离 1 条异常。”，保留 C001、C003，日志为 `requests[1]/screen_creators/row[2] invalid_field` |
| 已授权付费筛选分别抛出 `TimeoutError`、`ConnectionError`，后接普通筛选返回 C003 | 两组均抛出对应异常，调用 1 次，后续请求未执行 | 原先只处理 HTTP 等已知错误。在适配器调用处归一传输异常，保留执行结果未知，不自动重试 | 两组各调用 2 次，每个独立请求各 1 次。首条分别记录 `transport_timeout`、`connection_error`，第二条均输出 C003，异常正文未进入结果 |

补充验收中，P001 计划 mock 403 在修改前后均为“越权拒绝”，无计划成功行，后续独立筛选保留 C003。另用 mock 在首次 429 时修改收到的筛选条件，复测确认第二次调用仍使用原来的 US 条件，模拟等待 5 秒。

## 前期运行检查记录

- 直接调用 `plan_invite_batch` 工具，把虚构邮箱放入 `creatorIds` 后，检查原始返回值是否包含 `@`，首次结果为 `True`。请求只校验了非空字符串，未知 ID 会随失败行回显。现在对 ID 中两侧紧邻非空白字符的 `@` 做保守拦截，复测得到 `forbidden_parameter`，并在权限测试中加入断言。真实平台如有此类合法 ID，需对照其标识规范调整。
- 首次 CLI 检查中，议价异常只显示请求序号，连续两条 429 日志完全相同。排查发现线程 ID 只在成功返回后拼接，重试和停止共用一个错误码。将标识拼接移到调用前，并区分 `rate_limited_retry` 与 `rate_limited`。复跑后日志能定位 `T002 alignment_mismatch`，两次 429 也能分别识别。已加入回归断言。
- 目录发现模式测试通过后，在根目录用 `python -B -m unittest agent_bridge/test_agent_bridge.py` 复核，出现 `AttributeError: module 'agent_bridge' has no attribute 'check_negotiation_items'`。按路径运行时 Python 导入了同名命名空间包。测试在包上下文中改用相对导入，独立运行仍用脚本导入。两种入口复测均通过。
- 直接检查解析器发现 `decode('NaN')` 返回 `nan`。标准库默认接受非标准数值字面量。加入 `parse_constant` 拒绝处理后，NaN 和正负 Infinity 均能归入 `json_parse_error`，回归测试通过。
