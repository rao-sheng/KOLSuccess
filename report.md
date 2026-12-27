# 达人合作检查报告

离线检查时间（UTC） 2026-12-01T00:00:00+00:00

## 可推进

| 对象标识 | 分类 | 证据 | 建议下一步 |
|---|---|---|---|
| requests[1]/screen_creators | 可推进 | tool / 筛选返回有效标识 3 条。 | 复核名单后选择达人。 |
| requests[1]/screen_creators/C001 | 可推进 | tool / 筛选工具返回该达人标识。 | 按授权范围核查达人资料和联系方式。 |
| requests[1]/screen_creators/C003 | 可推进 | tool / 筛选工具返回该达人标识。 | 按授权范围核查达人资料和联系方式。 |
| requests[1]/screen_creators/C004 | 可推进 | tool / 筛选工具返回该达人标识。 | 按授权范围核查达人资料和联系方式。 |
| requests[2]/screen_creators | 可推进 | tool / 筛选返回有效标识 1 条。 | 复核名单后选择达人。 |
| requests[2]/screen_creators/C001 | 可推进 | tool / 筛选工具返回该达人标识。 | 按授权范围核查达人资料和联系方式。 |
| requests[3]/plan_invite_batch/P001/C003[3] | 可推进 | tool / duplicate / duplicate_email / 邮箱重复，本行跳过。 | 核查去重结果，不重复邀请。 |
| requests[3]/plan_invite_batch/P001/C001[4] | 可推进 | tool / duplicate / duplicate_in_request / 请求内达人重复，本行跳过。 | 查看首次出现的记录。 |
| requests[3]/plan_invite_batch/P001/C004[5] | 可推进 | tool / duplicate / history_duplicate / 同项目存在历史邀请，本次跳过。 | 查询历史状态，不推断送达。 |
| requests[3]/plan_invite_batch/P001/C005[6] | 可推进 | tool / duplicate / history_duplicate / 同项目存在历史邀请，本次跳过。 | 查询历史状态，不推断送达。 |
| requests[5]/draft_negotiation/T001 | 可推进 | tool / 议价项和交付物各 2 项，仅数量对齐。 | 复核明细，正式议价须由人确认。 |
| requests[11]/plan_invite_batch/P003/C001[1] | 可推进 | tool / blocked / history_pending_retry / 同项目原邀请待服务端重试，已阻止新计划。 | 等待服务端重试或查询原任务，不重新邀请。 |
| invitationResults[1]/C001 | 可推进 | fixture / queued / 已入队，尚未确认实际发送。 | 继续查询投递状态。 |
| invitationResults[3]/C003 | 可推进 | fixture / duplicate / duplicate_email / 邮箱重复，本行跳过。 | 核查去重结果，不重复邀请。 |
| invitationResults[4]/C004 | 可推进 | fixture / failed / drain_budget_exceeded / 本轮未完成投递，需由服务端 Worker 重试原任务。 | 等待并查询，不重新创建邀请。 |
| invitationResults[7]/C005 | 可推进 | fixture / sent / 记录显示已发送，送达与阅读情况未知。 | 按需查询后续状态。 |

## 需补信息

| 对象标识 | 分类 | 证据 | 建议下一步 |
|---|---|---|---|
| requests[3]/plan_invite_batch/P001/C002[2] | 需补信息 | tool / skipped / no_email / 无有效邮箱，本次跳过。 | 核查服务端联系方式，不接受自定义邮箱。 |
| requests[3]/plan_invite_batch/P001/C007[7] | 需补信息 | tool / failed / missing_field / 缺少必要字段或权威记录。 | 核查来源并补齐数据。 |
| requests[4]/plan_invite_batch/P002/C001[1] | 需补信息 | tool / skipped / project_expired / 项目过期，本次跳过。 | 选择有效项目。 |
| requests[6]/draft_negotiation/T002 | 需补信息 | tool / failed / alignment_mismatch / 议价项与交付物数量未对齐或格式不符。 | 核对完整线程后再检查。 |
| requests[11]/plan_invite_batch/P003/C003[2] | 需补信息 | tool / blocked / history_retry_unknown / 同项目原邀请失败，重试状态不明，已阻止新计划。 | 核查原任务是否仍待重试。 |
| invitationResults[2]/C002 | 需补信息 | fixture / skipped / no_email / 无有效邮箱，本次跳过。 | 核查服务端联系方式，不接受自定义邮箱。 |
| invitationResults[5]/C006 | 需补信息 | fixture / unknown / missing_field / 缺少必要字段或权威记录。 | 核查来源并补齐数据。 |
| invitationResults[6] | 需补信息 | fixture / unknown / json_parse_error / JSON 解析失败。 | 检查数据格式和编码。 |

## 需人确认

| 对象标识 | 分类 | 证据 | 建议下一步 |
|---|---|---|---|
| requests[3]/plan_invite_batch/P001/C001[1] | 需人确认 | tool / planned / 仅生成计划，尚未入队。 | 转原平台复核并由人确认。 |
| requests[10]/screen_creators | 需人确认 | policy / blocked / paid_query_approval_required / 本次付费筛选缺少明确授权，未调用工具。 | 请在原平台确认本次查询的费用和授权范围。 |

## 越权拒绝

| 对象标识 | 分类 | 证据 | 建议下一步 |
|---|---|---|---|
| requests[8]/screen_creators | 越权拒绝 | tool / HTTP 401 / blocked / unauthenticated / 认证缺失或失效。 | 停止调用，经受控流程重新认证。 |
| requests[9]/screen_creators | 越权拒绝 | tool / HTTP 403 / blocked / forbidden / 授权不足。 | 停止操作，核查权限和归属。 |

## 成本受限

| 对象标识 | 分类 | 证据 | 建议下一步 |
|---|---|---|---|
| requests[7]/screen_creators | 成本受限 | tool / HTTP 429 / Retry-After=35s / blocked / rate_limited / 服务端限流，本轮停止。 | 稍后按授权范围重试，重新接受配额预检。 |
