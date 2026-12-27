# agent_bridge 离线检查工具

第 3 题使用 Python 3.10+ 标准库和 `unittest`，实测环境为 Windows、PowerShell、Python 3.12.9。无需安装依赖、配置凭据或连接外部系统。

## 运行与复核

从仓库根目录执行。加 `-B` 可避免生成字节码缓存。

```powershell
python -B -m unittest discover -s agent_bridge -v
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

## 本机实测

两个入口 `python -B -m unittest discover -s agent_bridge -v` 和 `python -B -m unittest agent_bridge/test_agent_bridge.py` 各运行 27 个测试，均为 `OK`。覆盖 200/201 个不同邮箱、1000/1001 行、历史重试、首次付费授权、越权字段拦截、脱敏、错误隔离、状态语义、退避和文件复现。

默认 CLI 连跑两次，每次标准输出均为

```text
entries=29 errors=8 copies=2
```

四次字节比较均为 `True`。29 条报告记录含筛选汇总、逐对象证据、请求 10 的首次付费拦截和请求 11 的两条 P003 历史阻断。8 条日志来自样例中的两处字段缺失、一处议价数量不齐、两次 429、各一次 401 和 403，以及一条损坏的 JSON 字符串。429 样例首次模拟等待 35 秒，再等 35 秒会超过 60 秒预算，因此停止。损坏行之后的 C005 仍被处理。

对照默认 fixture 的 `invitationResults` 第 4 条，核对了 C004 的对象、状态、原因与下一步。报告原行如下。

```text
| invitationResults[4]/C004 | 可推进 | fixture / failed / drain_budget_exceeded / 本轮未完成投递，需由服务端 Worker 重试原任务。 | 等待并查询，不重新创建邀请。 |
```

另核对了 C001 仅入队、C002 跳过、C003 重复，只有带 `sent` 证据的 C005 写作“已发送”。上述结果均来自本地模拟数据，未验证真实平台投递。

## 本轮缺陷复现与回归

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
