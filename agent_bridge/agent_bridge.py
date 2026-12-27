"""Offline, read-only creator workflow. Run with Python 3.10+."""

import argparse
import json
import math
import re
import sys
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import partial
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_FIXTURE = HERE / "fixtures" / "fixtures.json"
MAX_INVITES = 200
CATEGORIES = ("可推进", "需补信息", "需人确认", "越权拒绝", "成本受限")


class Issue(ValueError):
    """Only internal reason codes may reach the report."""


class HttpError(Exception):
    def __init__(self, status, retry_after=None):
        self.status = status
        self.retry_after = retry_after


def fields(obj, required, optional=()):
    if not isinstance(obj, dict):
        raise Issue("invalid_field")
    if obj.keys() - set(required) - set(optional):
        raise Issue("forbidden_parameter")
    if set(required) - obj.keys():
        raise Issue("missing_field")


def string(value):
    if not isinstance(value, str) or not value.strip():
        raise Issue("invalid_field")
    return value.strip()


def number(value, integer=False):
    if type(value) is int or (not integer and type(value) is float and math.isfinite(value)):
        if value >= 0:
            return value
    raise Issue("invalid_field")


def timestamp(value):
    try:
        dt = datetime.fromisoformat(string(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise Issue("invalid_field")
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise Issue("invalid_field") from None


DEFAULTS = {"platform": "TikTok", "region": "Global", "language": "all", "mode": "pro"}
RANGES = {"follower": "followers", "avgViews": "avgViews"}


def screen_params(criteria):
    bounds = {key + side for key in RANGES for side in ("Min", "Max")}
    fields(criteria, (), set(DEFAULTS) | bounds | {"gender", "skinTone", "aiQuery"})
    result = DEFAULTS.copy()
    for key, value in criteria.items():
        result[key] = number(value, key.startswith("follower")) if key in bounds else string(value)
    for key in RANGES:
        if result.get(key + "Min", 0) > result.get(key + "Max", math.inf):
            raise Issue("invalid_range")
    if result["mode"] not in ("pro", "keyword"):
        raise Issue("invalid_field")
    if (result["mode"] == "keyword") != ("aiQuery" in result):
        raise Issue("invalid_query")
    return result


def matches(row, criteria):
    if row["hasContact"] is not True:
        return False
    for key in ("platform", "region", "language", "gender", "skinTone"):
        if key not in criteria or (key == "region" and criteria[key] == "Global"):
            continue
        if key == "language" and criteria[key] == "all":
            continue
        if string(row[key]) != criteria[key]:
            return False
    for key, attr in RANGES.items():
        if key + "Min" in criteria or key + "Max" in criteria:
            value = number(row[attr], key == "follower")
            if not criteria.get(key + "Min", 0) <= value <= criteria.get(key + "Max", math.inf):
                return False
    return criteria["mode"] == "pro" or criteria["aiQuery"].casefold() in string(row["name"]).casefold()


def filter_creators(creators, criteria, *, on_error=None):
    query = screen_params(criteria)
    found = []
    for index, row in enumerate(creators, 1):
        try:
            if not isinstance(row, dict):
                raise Issue("invalid_field")
            string(row["creatorId"])
            if matches(row, query):
                found.append(row)
        except (KeyError, Issue) as exc:
            if on_error:
                on_error(f"creators[{index}]", reason_of(exc))
    return sorted(found, key=lambda row: row["creatorId"].strip())


def creator_ids(values):
    if not isinstance(values, list) or not values:
        raise Issue("invalid_field")
    if len(values) > 1000:
        raise Issue("input_limit_exceeded")
    ids = [string(value) for value in values]
    # A mailbox placed in the ID list must not be echoed as an unknown creator.
    if any(re.search(r"\S@\S", cid) for cid in ids):
        raise Issue("forbidden_parameter")
    return ids


def plan_invite_batch(creators, project):
    """creators contains IDs only. project is a trusted server-side snapshot."""
    ids = creator_ids(creators)
    seen, mailboxes, rows = set(), set(), []
    try:
        expired = timestamp(project["expiresAt"]) <= timestamp(project["checkedAt"])
    except (KeyError, Issue, TypeError):
        expired = None

    def classify(cid):
        if cid in seen:
            return "duplicate", "duplicate_in_request"
        seen.add(cid)
        if expired is None:
            return "failed", "missing_field"
        if expired:
            return "skipped", "project_expired"
        emails, history = project.get("emails"), project.get("history")
        if not isinstance(emails, dict) or cid not in emails:
            return "failed", "missing_field"
        email = emails[cid]
        if email is None:
            return "skipped", "no_email"
        if not isinstance(email, str):
            return "failed", "invalid_field"
        email = email.strip().casefold()
        if not re.fullmatch(r"[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+", email):
            return "skipped", "no_email"
        if not isinstance(history, dict):
            return "failed", "missing_field"
        # Only this project's snapshot establishes the prior task's ownership.
        prior = history.get(cid)
        status = prior.get("status") if isinstance(prior, dict) else prior
        if status in ("queued", "sent"):
            return "duplicate", "history_duplicate"
        if status == "failed":
            if isinstance(prior, dict) and prior.get("reason") == "drain_budget_exceeded":
                return "blocked", "history_pending_retry"
            return "blocked", "history_retry_unknown"
        if cid in history and status != "skipped":
            return "failed", "unknown_result"
        if email in mailboxes:
            return "duplicate", "duplicate_email"
        mailboxes.add(email)
        return "planned", None

    for cid in ids:
        status, reason = classify(cid)
        row = {"creatorId": cid, "status": status}
        if reason:
            row["reason"] = reason
        rows.append(row)
    if len(mailboxes) > MAX_INVITES:
        for row in rows:
            if row["status"] == "planned":
                row.update(status="blocked", reason="batch_limit_exceeded")
    return rows


def check_negotiation_items(items, deliverables):
    return isinstance(items, list) and isinstance(deliverables, list) and len(items) == len(deliverables)


def validate_request(name, params):
    if name == "screen_creators":
        return screen_params(params)
    if name == "plan_invite_batch":
        fields(params, {"projectId", "creatorIds"})
        return {"projectId": string(params["projectId"]), "creatorIds": creator_ids(params["creatorIds"])}
    if name != "draft_negotiation":
        raise Issue("forbidden_tool")
    fields(params, {"threadId", "intent"}, {"changes"})
    intent = params["intent"]
    if intent not in ("counter", "accept", "reject"):
        raise Issue("invalid_field")
    if (intent == "counter") != ("changes" in params):
        raise Issue("invalid_field")
    changes = params.get("changes", [])
    if not isinstance(changes, list) or (intent == "counter" and not changes):
        raise Issue("invalid_field")
    seen = set()
    for change in changes:
        fields(change, {"deliverableId", "priceMinor"})
        did = string(change["deliverableId"])
        number(change["priceMinor"], integer=True)
        if did in seen:
            raise Issue("invalid_deliverable")
        seen.add(did)
    return {**params, "threadId": string(params["threadId"])}


def call_tool(tool_name, params, *, data=None, on_error=None, http=None):
    """HTTPS adapter seam. Validate before dispatch. Never accept context from params."""
    p = validate_request(tool_name, params)
    # Replace the offline lookup below with an authorized read-only HTTPS adapter.
    # Normalize HTTP failures to HttpError(status, Retry-After), discarding bodies.
    if http is not None:
        if not isinstance(http, dict):
            raise Issue("invalid_field")
        raise HttpError(http["status"], http.get("retryAfter"))
    if data is None:
        data = load_fixture(DEFAULT_FIXTURE)
    if tool_name == "screen_creators":
        rows = filter_creators(data["creators"], p, on_error=on_error)
        return [row["creatorId"].strip() for row in rows]
    if tool_name == "plan_invite_batch":
        project = data["projects"].get(p["projectId"], {})
        if not isinstance(project, dict):
            raise Issue("invalid_field")
        return plan_invite_batch(p["creatorIds"], {
            **project, "checkedAt": data["checkedAt"], "emails": data["emails"]
        })
    thread = data["threads"][p["threadId"]]
    if not isinstance(thread, dict):
        raise Issue("invalid_field")
    items, deliverables = thread["negotiationItems"], thread["deliverables"]
    if not check_negotiation_items(items, deliverables):
        raise Issue("alignment_mismatch")
    if any(c["deliverableId"].strip() not in deliverables for c in p.get("changes", [])):
        raise Issue("invalid_deliverable")
    return len(items)


def retry_seconds(value, now):
    if type(value) is int:
        return value if value >= 0 else None
    if not isinstance(value, str):
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]+", value):
        try:
            return int(value)
        except ValueError:
            return None
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is not None:
            return max(0, math.ceil(date.timestamp() - now))
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return None


def query_with_retry(tool, name, params, authorized, now, wait, log):
    """Only explicitly authorized screening can retry. Offline waits advance virtual time."""
    elapsed = 0
    for attempt in range(3):
        try:
            # Screening params are scalar. Keep the original query for any retry.
            return tool(name, params.copy() if name == "screen_creators" else params)
        except TimeoutError:
            raise Issue("transport_timeout") from None
        except ConnectionError:
            raise Issue("connection_error") from None
        except OSError:
            raise Issue("transport_error") from None
        except HttpError as exc:
            if type(exc.status) is not int or exc.status != 429:
                raise
            delay = retry_seconds(exc.retry_after, now + elapsed)
            if (name != "screen_creators" or authorized is not True or attempt == 2
                    or delay is None or elapsed + delay > 60):
                raise HttpError(429, delay) from None
            log("rate_limited_retry", 429, delay)
            wait(delay)
            elapsed += delay


# (category, evidence, next action). Never interpolate tool descriptions or error text.
INVITES = {
    ("planned", None): ("需人确认", "仅生成计划，尚未入队。", "转原平台复核并由人确认。"),
    ("blocked", "batch_limit_exceeded"): ("需补信息", "可邀请邮箱超过 200 个，整批不可提交。", "请人工调整批次范围。"),
    ("blocked", "history_pending_retry"): ("可推进", "同项目原邀请待服务端重试，已阻止新计划。", "等待服务端重试或查询原任务，不重新邀请。"),
    ("blocked", "history_retry_unknown"): ("需补信息", "同项目原邀请失败，重试状态不明，已阻止新计划。", "核查原任务是否仍待重试。"),
    ("skipped", "project_expired"): ("需补信息", "项目过期，本次跳过。", "选择有效项目。"),
    ("skipped", "no_email"): ("需补信息", "无有效邮箱，本次跳过。", "核查服务端联系方式，不接受自定义邮箱。"),
    ("duplicate", "duplicate_in_request"): ("可推进", "请求内达人重复，本行跳过。", "查看首次出现的记录。"),
    ("duplicate", "duplicate_email"): ("可推进", "邮箱重复，本行跳过。", "核查去重结果，不重复邀请。"),
    ("duplicate", "history_duplicate"): ("可推进", "同项目存在历史邀请，本次跳过。", "查询历史状态，不推断送达。"),
    ("queued", None): ("可推进", "已入队，尚未确认实际发送。", "继续查询投递状态。"),
    ("sent", None): ("可推进", "记录显示已发送，送达与阅读情况未知。", "按需查询后续状态。"),
    ("failed", "drain_budget_exceeded"): ("可推进", "本轮未完成投递，需由服务端 Worker 重试原任务。", "等待并查询，不重新创建邀请。"),
}

INVITE_BLOCKERS = {
    "planned": "正式邀请仍需人工确认。",
    "queued": "尚无实际发送结果，不能确认送达。",
    "duplicate": "本行重复，不能再次邀请。",
    "no_email": "缺少服务端认可的收件邮箱。",
    "project_expired": "过期项目不能发起邀请。",
    "batch_limit_exceeded": "整批超限，不能提交。",
    "history_pending_retry": "原任务待服务端重试，不能创建新邀请。",
    "history_retry_unknown": "原任务重试状态未核实，不能重新邀请。",
    "drain_budget_exceeded": "本轮投递未完成，须由服务端重试原任务，不能另建邀请。",
}

PROBLEMS = {
    "missing_field": ("缺少必要字段或权威记录。", "核查来源并补齐数据。"),
    "invalid_field": ("字段类型或取值无效。", "核对输入契约。"),
    "invalid_query": ("模式和关键词不匹配。", "仅在 keyword 模式提供非空关键词。"),
    "invalid_range": ("筛选下限超过上限。", "修正数值区间。"),
    "input_limit_exceeded": ("原始输入超过 1000 行，整批拒绝。", "请人工调整范围。"),
    "alignment_mismatch": ("议价项与交付物数量未对齐或格式不符。", "核对完整线程后再检查。"),
    "invalid_deliverable": ("交付物未知或重复。", "核对线程内交付物标识。"),
    "unknown_result": ("无法确认返回状态。", "人工核查原始记录。"),
    "unknown_reason": ("已返回失败状态，具体原因无法确认。", "核查原任务，勿自行重试。"),
    "plan_mapping_mismatch": ("计划行数或达人标识与请求不符，整批已拦截。", "核对工具返回顺序及对象标识。"),
    "plan_limit_conflict": ("候选数量或批次限制标记冲突，整批已拦截。", "由服务端复核邮箱去重和批次上限。"),
    "plan_duplicate_conflict": ("同一达人的重复行违反请求内去重规则。", "核查该达人的全部计划行。"),
    "json_parse_error": ("JSON 解析失败。", "检查数据格式和编码。"),
    "invalid_fixture": ("数据文件结构或检查时间无效。", "核对 fixture 契约。"),
    "read_error": ("无法读取数据文件。", "检查输入路径和读取权限。"),
    "forbidden_parameter": ("包含契约外参数。", "移除越权字段，仅提交允许的参数。"),
    "forbidden_tool": ("工具未获准使用。", "仅使用授权查询、计划和草稿检查。"),
    "unauthenticated": ("认证缺失或失效。", "停止调用，经受控流程重新认证。"),
    "forbidden": ("授权不足。", "停止操作，核查权限和归属。"),
    "rate_limited": ("服务端限流，本轮停止。", "稍后按授权范围重试，重新接受配额预检。"),
    "transport_timeout": ("调用超时，执行结果未知。", "先核查原请求及可能的扣费，不自动重试。"),
    "connection_error": ("连接异常，执行结果未知。", "先核查原请求及可能的扣费，不自动重试。"),
    "transport_error": ("传输异常，执行结果未知。", "先核查原请求及可能的扣费，不自动重试。"),
}


def reason_of(exc):
    if isinstance(exc, KeyError):
        return "missing_field"
    if isinstance(exc, (json.JSONDecodeError, UnicodeError, RecursionError)):
        return "json_parse_error"
    if isinstance(exc, Issue) and str(exc) in PROBLEMS:
        return str(exc)
    return "unknown_result"


def safe_id(value, fallback):
    # IDs outside the local display alphabet are represented by their row index.
    return value if isinstance(value, str) and re.fullmatch(r"[\w.-]{1,80}", value) else fallback


class Report:
    def __init__(self):
        self.entries = []
        self.errors = []

    def add(self, obj, category, fact, action, source="fixture", *, blocker=None, **details):
        evidence = {"source": source, "object_id": obj, "fact": fact}
        evidence.update({k: v for k, v in details.items() if v is not None})
        self.entries.append({
            "category": category, "confidence": 1.0,
            "blockers": [blocker] if blocker else [],
            "recommended_next_action": action, "evidence": [evidence],
        })

    def log(self, obj, code, http=None, delay=None):
        parts = [obj, code]
        if http is not None:
            parts.append(f"HTTP={http}")
        if delay is not None:
            parts.append(f"Retry-After={delay}s")
        self.errors.append(" ".join(parts))

    def issue(self, obj, code, http=None, delay=None, source="fixture", *, status=None):
        category = "需补信息"
        if code in ("forbidden_parameter", "forbidden_tool", "unauthenticated", "forbidden"):
            category = "越权拒绝"
        elif code == "rate_limited":
            category = "成本受限"
        self.log(obj, code, http, delay)
        fact, action = PROBLEMS[code]
        if status is None:
            # A bridge error alone is not evidence that delivery failed.
            if category in ("越权拒绝", "成本受限") or code == "input_limit_exceeded":
                status = "blocked"
            elif code in ("alignment_mismatch", "invalid_deliverable"):
                status = "failed"
            else:
                status = "unknown"
        blocker = {
            "unknown": "结果未核实，不能据此确认业务状态。",
            "blocked": "当前请求被拦截，不能继续执行。",
            "failed": "本项处理失败，需核查后才能继续。",
        }[status]
        self.add(obj, category, fact, action, source, blocker=blocker, status=status, reason=code,
                 http_status=http, retry_after_seconds=delay)

    def screening(self, obj, result):
        if not isinstance(result, list):
            raise Issue("unknown_result")
        valid = []
        for i, cid in enumerate(result, 1):
            ref = safe_id(cid.strip(), None) if isinstance(cid, str) else None
            if ref is None:
                self.issue(f"{obj}/row[{i}]", "invalid_field", source="tool")
            else:
                valid.append(ref)
        invalid = len(result) - len(valid)
        fact = f"筛选返回有效标识 {len(valid)} 条。"
        if invalid:
            self.add(obj, "需补信息", fact + f"已隔离 {invalid} 条异常。", "核查异常行，其余标识可继续复核。", "tool",
                     blocker="异常行不能纳入筛选名单。")
        else:
            self.add(obj, "可推进", fact, "复核名单后选择达人。", "tool")
        for ref in valid:
            self.add(f"{obj}/{ref}", "可推进", "筛选工具返回该达人标识。", "按授权范围核查达人资料和联系方式。", "tool")

    def plan(self, obj, ids, rows):
        # Validate the complete response before publishing any candidate.
        if (not isinstance(rows, list) or len(rows) != len(ids)
                or any(not isinstance(row, dict) or row.get("creatorId") != cid
                       for cid, row in zip(ids, rows))):
            self.issue(obj, "plan_mapping_mismatch", source="tool", status="blocked")
            return
        planned = sum(row.get("status") == "planned" for row in rows)
        over_limit = any(row.get("status") == "blocked" and row.get("reason") == "batch_limit_exceeded"
                         for row in rows)
        if planned > MAX_INVITES or (planned and over_limit):
            self.issue(obj, "plan_limit_conflict", source="tool", status="blocked")
            return

        seen, conflicts = set(), set()
        for cid, row in zip(ids, rows):
            repeated = (row.get("status"), row.get("reason")) == ("duplicate", "duplicate_in_request")
            if repeated != (cid in seen):
                conflicts.add(cid)
            seen.add(cid)
        for i, (cid, row) in enumerate(zip(ids, rows), 1):
            target = f"{obj}/{safe_id(cid, 'creator')}[{i}]"
            if cid in conflicts:
                self.issue(target, "plan_duplicate_conflict", source="tool")
                continue
            try:
                self.invite(target, row, plan=True)
            except (KeyError, Issue) as exc:
                self.issue(target, reason_of(exc), source="tool")

    def invite(self, obj, row, *, plan=False):
        status, reason = row["status"], row.get("reason")
        source = "tool" if plan else "fixture"
        if not isinstance(status, str) or (reason is not None and not isinstance(reason, str)):
            raise Issue("invalid_field")
        if status == "failed" and reason != "drain_budget_exceeded":
            code = reason if reason in ("missing_field", "invalid_field", "unknown_result") else "unknown_reason"
            self.issue(obj, code, source=source, status="failed")
            return
        if status in ("duplicate", "skipped", "blocked") and reason is None:
            raise Issue("missing_field")
        pair = (status, reason)
        if (pair not in INVITES or (plan and status in ("queued", "sent", "failed"))
                or (not plan and status in ("planned", "blocked"))):
            self.issue(obj, "unknown_result", source=source)
            return
        blocker = INVITE_BLOCKERS.get(status) or INVITE_BLOCKERS.get(reason)
        self.add(obj, *INVITES[pair], source, blocker=blocker, status=status, reason=reason)

    def markdown(self, checked_at):
        simulated_time = timestamp(checked_at).strftime("%Y-%m-%d %H:%M:%S UTC")
        lines = ["# 达人合作检查报告", "", f"模拟业务时间：{simulated_time}", ""]
        for category in CATEGORIES:
            lines.extend([f"## {category}", "", "| 对象标识 | 分类 | 证据 | 建议下一步 |", "|---|---|---|---|"])
            for entry in self.entries:
                if entry["category"] != category:
                    continue
                e = entry["evidence"][0]
                parts = [e["source"]]
                if "http_status" in e:
                    parts.append(f"HTTP {e['http_status']}")
                if "retry_after_seconds" in e:
                    parts.append(f"Retry-After={e['retry_after_seconds']}s")
                parts.extend(e[k] for k in ("status", "reason", "fact") if k in e)
                lines.append(f"| {e['object_id']} | {category} | {' / '.join(parts)} | {entry['recommended_next_action']} |")
            lines.append("")
        return "\n".join(lines)


def reject_constant(_value):
    # The stdlib otherwise accepts non-JSON literals NaN and +/-Infinity.
    raise Issue("json_parse_error")


def decode(raw):
    try:
        return json.loads(raw, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise Issue("json_parse_error") from None


def load_fixture(path):
    data = decode(path.read_text(encoding="utf-8-sig"))
    types = {"creators": list, "emails": dict, "projects": dict, "threads": dict,
             "requests": list, "invitationResults": list, "checkedAt": str}
    if not isinstance(data, dict) or any(not isinstance(data.get(k), t) for k, t in types.items()):
        raise Issue("invalid_fixture")
    try:
        timestamp(data["checkedAt"])
    except Issue:
        raise Issue("invalid_fixture") from None
    return data


def records(rows, label, report):
    for index, row in enumerate(rows, 1):
        obj = f"{label}[{index}]"
        try:
            if isinstance(row, str):
                row = decode(row)
            if not isinstance(row, dict):
                raise Issue("invalid_field")
            yield obj, row
        except Issue as exc:
            report.issue(obj, reason_of(exc))


def run_workflow(data, *, tool=None, wait=lambda seconds: None):
    report = Report()
    now = timestamp(data["checkedAt"]).timestamp()
    for obj, req in records(data["requests"], "requests", report):
        try:
            name, params = req["tool"], req["params"]
            p = validate_request(name, params)
            obj += "/" + name
            if name == "draft_negotiation":
                obj += "/" + safe_id(p["threadId"], "thread")
            elif name == "plan_invite_batch":
                obj += "/" + safe_id(p["projectId"], "project")
                requested_ids = p["creatorIds"].copy()
            elif name == "screen_creators":
                # Trusted fixture metadata, never accepted in tool params.
                paid = req.get("paid", False)
                if type(paid) is not bool:
                    raise Issue("invalid_field")
                if paid and req.get("authorized") is not True:
                    report.add(obj, "需人确认", "本次付费筛选缺少明确授权，未调用工具。",
                               "请在原平台确认本次查询的费用和授权范围。", "policy",
                               blocker="未获本次付费授权，不能发起查询。",
                               status="blocked", reason="paid_query_approval_required")
                    continue
            invoke = tool or partial(call_tool, data=data, on_error=report.issue, http=req.get("http"))
            result = query_with_retry(invoke, name, p, req.get("authorized"), now, wait, partial(report.log, obj))
            if name == "screen_creators":
                report.screening(obj, result)
            elif name == "plan_invite_batch":
                report.plan(obj, requested_ids, result)
            else:
                count = number(result, integer=True)
                report.add(obj, "可推进", f"议价项和交付物各 {count} 项，仅数量对齐。",
                           "复核明细，正式议价须由人确认。", "tool")
        except HttpError as exc:
            status = exc.status if type(exc.status) is int and 100 <= exc.status <= 599 else None
            code = {429: "rate_limited", 401: "unauthenticated", 403: "forbidden"}.get(status, "unknown_result")
            report.issue(obj, code, status, exc.retry_after if status == 429 else None, "tool")
        except (Issue, KeyError, json.JSONDecodeError, UnicodeError) as exc:
            report.issue(obj, reason_of(exc), source="tool")

    for obj, row in records(data["invitationResults"], "invitationResults", report):
        try:
            obj += "/" + safe_id(string(row["creatorId"]), "creator")
            report.invite(obj, row)
        except (Issue, KeyError) as exc:
            report.issue(obj, reason_of(exc))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--output-dir", type=Path, default=HERE.parent, help="root for both output copies")
    args = parser.parse_args(argv)
    try:
        data = load_fixture(args.fixture)
    except (OSError, Issue, UnicodeError) as exc:
        code = "read_error" if isinstance(exc, OSError) else reason_of(exc)
        report = Report()
        report.issue("fixture", code)
        markdown = f"# 检查中止\n\nfixture / {code}，未生成业务结果。\n"
        print(f"fixture: {code}", file=sys.stderr)
        rc = 2
    else:
        report = run_workflow(data)
        checked = timestamp(data["checkedAt"])
        markdown = report.markdown(checked.isoformat())
        rc = 0
    log = "".join(line + "\n" for line in report.errors)
    try:
        for folder in (args.output_dir, args.output_dir / "agent_bridge"):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "report.md").write_bytes(markdown.encode("utf-8"))
            (folder / "errors.log").write_bytes(log.encode("utf-8"))
    except OSError:
        print("output: write_error", file=sys.stderr)
        return 1
    if not rc:
        print(f"entries={len(report.entries)} errors={len(report.errors)} copies=2")
    return rc


if __name__ == "__main__":
    sys.exit(main())
