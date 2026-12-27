import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, call

if __package__:
    from . import agent_bridge as bridge
else:
    import agent_bridge as bridge


def fixture():
    return bridge.load_fixture(bridge.DEFAULT_FIXTURE)


def project(count=1):
    return {
        "checkedAt": "2026-12-01T00:00:00Z", "expiresAt": "2026-12-02T00:00:00Z",
        "history": {}, "emails": {str(i): f"test{i}@example.invalid" for i in range(count)},
    }


class ScreeningTests(unittest.TestCase):
    def test_defaults_and_strict_contact(self):
        rows = fixture()["creators"]
        for value in (1, "true", None, False, {}, []):
            rows.append(dict(rows[0], creatorId="extra", hasContact=value))
        self.assertEqual([r["creatorId"] for r in bridge.filter_creators(rows, {})],
                         ["C001", "C003", "C004"])
        self.assertEqual(bridge.call_tool("screen_creators", {"platform": "Instagram"}), ["C005"])

    def test_keyword_filters_ranges_and_stability(self):
        row = fixture()["creators"][1]
        criteria = dict(mode="keyword", aiQuery=" iN ", platform=" TikTok ", region="US",
                        language="en", skinTone="medium", gender="female", followerMin=10000,
                        followerMax=10000, avgViewsMin=1200.5, avgViewsMax=1200.5)
        rows = [dict(row, creatorId="Z"), row, dict(row, name="Lin")]
        for key, val in [("region", "JP"), ("language", "fr"), ("platform", "X"), ("gender", "male"),
                         ("skinTone", "light"), ("followers", 9999), ("followers", 10001),
                         ("avgViews", 1200.4), ("avgViews", 1200.6), ("name", "Lia")]:
            rows.append({**row, key: val})
        self.assertEqual(bridge.filter_creators(rows, criteria), [rows[1], rows[2], rows[0]])

    def test_invalid_criteria(self):
        for params in [{"mode": "keyword"}, {"aiQuery": "x"}, {"mode": "other"}, {"region": " "},
                       {"followerMin": True}, {"followerMax": 3.2}, {"avgViewsMin": -1},
                       {"avgViewsMax": float("inf")}, {"avgViewsMin": float("nan")},
                       {"followerMin": 2, "followerMax": 1}, {"avgViewsMin": 1, "avgViewsMax": 0}]:
            with self.subTest(params=params), self.assertRaises(bridge.Issue):
                bridge.filter_creators([], params)

    def test_missing_creator_does_not_hide_next(self):
        data = fixture()
        data["creators"].insert(0, {"creatorId": "missingContact"})
        data["requests"] = data["requests"][:1]
        data["invitationResults"] = []
        result = bridge.run_workflow(data)
        self.assertIn("creators[1] missing_field", result.errors)
        self.assertIn("C001", result.markdown(data["checkedAt"]))


class PlanTests(unittest.TestCase):
    def test_history_rows_block_retries_before_email_dedup(self):
        p = project()
        for prior, status, reason in [
            ({"status": "queued"}, "duplicate", "history_duplicate"),
            ({"status": "sent"}, "duplicate", "history_duplicate"),
            ({"status": "failed", "reason": "drain_budget_exceeded"}, "blocked", "history_pending_retry"),
            ("failed", "blocked", "history_retry_unknown"),
            ({"status": "failed"}, "blocked", "history_retry_unknown"),
            ({"status": "failed", "reason": "private"}, "blocked", "history_retry_unknown"),
        ]:
            with self.subTest(prior=prior):
                p["history"]["0"] = prior
                p["emails"]["1"] = p["emails"]["0"]
                rows = bridge.plan_invite_batch(["0", "1"], p)
                self.assertEqual(rows, [{"creatorId": "0", "status": status, "reason": reason},
                                        {"creatorId": "1", "status": "planned"}])

    def test_history_scope_and_plan_advice(self):
        data = fixture()
        # C004 has a standalone failed delivery and a queued P001 task, but no P003 history.
        data["requests"] = [{"tool": "plan_invite_batch", "params": {
            "projectId": "P003", "creatorIds": ["C001", "C003", "C004"]}}]
        entries = bridge.run_workflow(data).entries
        pending, unknown, independent = entries[:3]
        self.assertEqual(pending["evidence"][0]["reason"], "history_pending_retry")
        self.assertIn("查询原任务", pending["recommended_next_action"])
        self.assertEqual(unknown["category"], "需补信息")
        self.assertIn("核查", unknown["recommended_next_action"])
        self.assertEqual(independent["evidence"][0]["status"], "planned")
        self.assertIn("P003/C004", independent["evidence"][0]["object_id"])

    def test_authoritative_email_and_dedup_order(self):
        p = project()
        p["emails"].update(a=" TEST0@EXAMPLE.invalid ", b=None, c="bad", d="test0@example.invalid")
        p["history"] = {"a": "queued", "d": "sent"}
        rows = bridge.plan_invite_batch(["a", "0", "a", "b", "c", "d", "missing"], p)
        self.assertEqual([r.get("reason") for r in rows], [
            "history_duplicate", None, "duplicate_in_request", "no_email", "no_email",
            "history_duplicate", "missing_field"])
        self.assertEqual(rows[1], {"creatorId": "0", "status": "planned"})
        self.assertEqual(rows[-1]["status"], "failed")
        self.assertNotIn("@", str(rows))
        p["history"] = {}
        rows = bridge.plan_invite_batch(["0", "a"], p)
        self.assertEqual(rows[1]["reason"], "duplicate_email")

    def test_expired_even_at_deadline(self):
        p = project()
        p["expiresAt"] = "2026-12-01T08:00:00+08:00"
        rows = bridge.plan_invite_batch(["unknown", "unknown"], p)
        self.assertEqual([r["reason"] for r in rows], ["project_expired", "duplicate_in_request"])
        del p["expiresAt"]
        self.assertEqual(bridge.plan_invite_batch(["0"], p)[0]["reason"], "missing_field")

    def test_limit_after_dedup_no_truncation(self):
        p = project(202)
        p["emails"].update(dup="test0@example.invalid", empty=None)
        p["history"]["201"] = "queued"
        ids = [str(i) for i in range(200)] + ["0", "dup", "empty", "201"]
        rows = bridge.plan_invite_batch(ids, p)
        self.assertEqual(sum(r["status"] == "planned" for r in rows), 200)
        over = bridge.plan_invite_batch(ids + ["200"], p)
        self.assertEqual(len(over), 205)
        self.assertEqual(over[200:204], rows[-4:])
        self.assertTrue(all(r["status"] == "blocked" and r["reason"] == "batch_limit_exceeded"
                            for r in over[:200] + over[-1:]))
        self.assertNotIn("planned", str(over))

    def test_input_limit_before_dedup(self):
        rows = bridge.plan_invite_batch(["0"] * 1000, project())
        self.assertEqual(len(rows), 1000)
        self.assertEqual(rows[-1]["reason"], "duplicate_in_request")
        with self.assertRaisesRegex(bridge.Issue, "input_limit_exceeded"):
            bridge.plan_invite_batch(["0"] * 1001, project())

    def test_no_overrides_or_write_tools(self):
        data = fixture()
        for index, keys in [(0, ["pointsBalance", "hasContact", "skipQuota"]),
                            (2, ["email", "recipientEmail", "sendNow", "skipConfirmation", "history"]),
                            (4, ["idempotencyKey", "threadVersion", "brandId", "submit"])]:
            req = data["requests"][index]
            for key in keys:
                with self.subTest(key=key), self.assertRaisesRegex(bridge.Issue, "forbidden_parameter"):
                    bridge.call_tool(req["tool"], {**req["params"], key: "extra"})
        with self.assertRaises(bridge.Issue):
            bridge.plan_invite_batch([{"creatorId": "0", "email": "extra"}], project())
        with self.assertRaisesRegex(bridge.Issue, "forbidden_parameter"):
            bridge.call_tool("plan_invite_batch", {
                "projectId": "P001", "creatorIds": ["demo@example.invalid"]})
        with self.assertRaisesRegex(bridge.Issue, "forbidden_tool"):
            bridge.call_tool("send_invite", {})

    def test_alignment_only_no_mutation(self):
        self.assertTrue(bridge.check_negotiation_items([1], ["a"]))
        self.assertFalse(bridge.check_negotiation_items([], ["a"]))
        self.assertFalse(bridge.check_negotiation_items("a", ["a"]))
        data = fixture()
        before = copy.deepcopy(data)
        req = data["requests"][4]
        self.assertEqual(bridge.call_tool(req["tool"], req["params"], data=data), 2)
        self.assertEqual(data, before)
        change = req["params"]["changes"][0]
        for changes in [[], [change, change], [dict(change, deliverableId="absent")],
                        [dict(change, priceMinor=True)], [dict(change, submit=True)]]:
            with self.assertRaises(bridge.Issue):
                bridge.call_tool(req["tool"], dict(req["params"], changes=changes), data=data)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        self.data["requests"] = [{"tool": "screen_creators", "params": {}, "authorized": True}]
        self.data["invitationResults"] = []

    def test_unknown_deliveries_are_isolated_not_failed(self):
        self.data["requests"] = []
        self.data["invitationResults"] = [
            {"creatorId": "A"}, {"creatorId": "B", "status": "private"},
            "{bad-json", {"creatorId": "C", "status": "sent"},
        ]
        report = bridge.run_workflow(self.data)
        rows = [e["evidence"][0] for e in report.entries]
        self.assertEqual([r["status"] for r in rows], ["unknown"] * 3 + ["sent"])
        self.assertEqual([r["reason"] for r in rows[:3]], ["missing_field", "unknown_result", "json_parse_error"])
        self.assertEqual([e["category"] for e in report.entries], ["需补信息"] * 3 + ["可推进"])
        self.assertEqual(len(report.errors), 3)
        self.assertNotIn("private", str(report.entries) + str(report.errors))
        self.assertIn("fixture / unknown / missing_field", report.markdown(self.data["checkedAt"]))

    def test_explicit_failures_are_distinct_from_missing_delivery_evidence(self):
        report = bridge.run_workflow(fixture())
        rows = {v["object_id"]: v for entry in report.entries for v in entry["evidence"]}
        plan = rows["requests[3]/plan_invite_batch/P001/C007[7]"]
        delivery = rows["invitationResults[5]/C006"]
        drain = rows["invitationResults[4]/C004"]
        self.assertEqual((plan["status"], plan["reason"]), ("failed", "missing_field"))
        self.assertEqual((delivery["status"], delivery["reason"]), ("unknown", "missing_field"))
        self.assertEqual((drain["status"], drain["reason"]), ("failed", "drain_budget_exceeded"))

    def test_blockers_describe_restrictions_even_when_querying_can_continue(self):
        report = bridge.run_workflow(fixture())
        by_id = {e["evidence"][0]["object_id"]: e for e in report.entries}
        for key in ("requests[11]/plan_invite_batch/P003/C001[1]", "invitationResults[4]/C004"):
            entry = by_id[key]
            self.assertEqual(entry["category"], "可推进")
            self.assertIn("重试", "".join(entry["blockers"]))
            self.assertNotIn(entry["evidence"][0]["fact"], entry["blockers"])
        self.assertEqual(by_id["requests[1]/screen_creators"]["blockers"], [])
        self.assertEqual(by_id["invitationResults[7]/C005"]["blockers"], [])

    def mock_plan(self, ids, rows):
        self.data["requests"] = [{"tool": "plan_invite_batch",
                                  "params": {"projectId": "P001", "creatorIds": ids}}]
        return bridge.run_workflow(self.data, tool=Mock(return_value=rows))

    def test_duplicate_planned_conflict_isolated_by_id(self):
        ids = ["A", "B", "A"]
        result = self.mock_plan(ids, [dict(creatorId=cid, status="planned") for cid in ids])
        rows = [e["evidence"][0] for e in result.entries]
        self.assertEqual([r["status"] for r in rows], ["unknown", "planned", "unknown"])
        self.assertEqual(rows[2]["reason"], "plan_duplicate_conflict")
        self.assertIn("P001/B[2]", rows[1]["object_id"])

    def test_plan_candidate_limit_and_consistent_batch_block(self):
        ids = [str(i) for i in range(201)]
        rows = [dict(creatorId=cid, status="planned") for cid in ids]
        accepted = self.mock_plan(ids[:200], rows[:200])
        self.assertEqual(sum(e["evidence"][0]["status"] == "planned" for e in accepted.entries), 200)
        for last in (rows[-1], dict(creatorId="200", status="blocked", reason="batch_limit_exceeded")):
            with self.subTest(last=last):
                report = self.mock_plan(ids, rows[:-1] + [last])
                self.assertEqual(len(report.entries), 1)
                self.assertEqual(report.entries[0]["category"], "需补信息")
                self.assertEqual(report.entries[0]["evidence"][0]["status"], "blocked")
                self.assertNotIn("planned", report.markdown(self.data["checkedAt"]))

    def test_plan_mapping_requires_matching_count_and_ids(self):
        for returned in (["A"], ["A", "X"], ["B", "A"], ["A", "B", "C"]):
            with self.subTest(returned=returned):
                report = self.mock_plan(["A", "B"], [dict(creatorId=c, status="planned") for c in returned])
                self.assertEqual(len(report.entries), 1)
                self.assertEqual(report.entries[0]["evidence"][0]["reason"], "plan_mapping_mismatch")
                self.assertNotIn("planned", str(report.entries))
                self.assertEqual(len(report.errors), 1)

    def test_plan_delivery_status_is_unknown_and_next_valid_row_survives(self):
        ids = ["A", "B", "C", "D"]
        rows = [dict(creatorId=c, status=s) for c, s in zip(ids, ("sent", "queued", "failed", "planned"))]
        rows[2]["reason"] = "drain_budget_exceeded"
        report = self.mock_plan(ids, rows)
        self.assertEqual([e["evidence"][0]["status"] for e in report.entries], ["unknown"] * 3 + ["planned"])
        self.assertNotIn("已发送", report.markdown(self.data["checkedAt"]))
        self.assertNotIn("Worker", str(report.entries))
        self.assertEqual(len(report.errors), 3)

    def test_invalid_creator_ids_reject_one_request_only(self):
        self.data["requests"].insert(0, {"tool": "plan_invite_batch",
                                         "params": {"projectId": "P001", "creatorIds": ["A", None]}})
        tool = Mock(return_value=["B"])
        result = bridge.run_workflow(self.data, tool=tool)
        tool.assert_called_once_with("screen_creators", bridge.DEFAULTS)
        self.assertEqual(result.entries[0]["evidence"][0]["reason"], "invalid_field")
        self.assertIn("requests[2]/screen_creators/B", str(result.entries))

    def test_paid_approval_before_first_call_only_from_context(self):
        req = {"tool": "screen_creators", "params": {}, "paid": True}
        self.data["requests"] = [req, dict(req, authorized=False), dict(req, authorized=1),
                                 dict(req, authorized="true"), dict(req, paid=False)]
        tool = Mock(return_value=["C001"])
        report = bridge.run_workflow(self.data, tool=tool)
        tool.assert_called_once_with("screen_creators", bridge.DEFAULTS)
        self.assertEqual([e["category"] for e in report.entries], ["需人确认"] * 4 + ["可推进"] * 2)
        for entry in report.entries[:4]:
            self.assertEqual(entry["evidence"][0]["reason"], "paid_query_approval_required")
        self.assertIn("requests[5]", report.entries[-1]["evidence"][0]["object_id"])

    def test_paid_context_and_balance_cannot_be_tool_params(self):
        self.data["requests"] = [{"tool": "screen_creators", "paid": True, "params": {key: value}}
                                 for key, value in [("paid", False), ("authorized", True), ("pointsBalance", 1)]]
        tool = Mock()
        report = bridge.run_workflow(self.data, tool=tool)
        tool.assert_not_called()
        self.assertEqual([e["category"] for e in report.entries], ["越权拒绝"] * 3)

    def test_authorized_paid_retry_keeps_same_screening_scope(self):
        self.data["requests"][0].update(paid=True, params={"region": "US"})
        seen = []

        def adapter(name, params):
            seen.append((name, params.copy()))
            if len(seen) == 1:
                params["region"] = "Global"
                raise bridge.HttpError(429, "5")
            return ["C001"]

        wait = Mock()
        report = bridge.run_workflow(self.data, tool=adapter, wait=wait)
        self.assertEqual(seen, [("screen_creators", dict(bridge.DEFAULTS, region="US"))] * 2)
        wait.assert_called_once_with(5)
        self.assertEqual(report.entries[-1]["category"], "可推进")

    def test_screening_bad_row_isolated_and_valid_count(self):
        tool = Mock(return_value=["C001", None, "C003"])
        report = bridge.run_workflow(self.data, tool=tool)
        self.assertEqual(report.errors, ["requests[1]/screen_creators/row[2] invalid_field"])
        facts = {e["evidence"][0]["object_id"]: e["evidence"][0]["fact"] for e in report.entries}
        self.assertIn("有效标识 2 条", facts["requests[1]/screen_creators"])
        for cid in ("C001", "C003"):
            self.assertIn(f"requests[1]/screen_creators/{cid}", facts)
        self.assertNotIn("hasContact", str(facts))
        self.assertNotIn("符合筛选条件", str(facts))

    def test_transport_failures_do_not_retry_or_leak(self):
        self.data["requests"][0].update(paid=True, params={"region": "US"})
        self.data["requests"].append({"tool": "screen_creators", "params": {}})
        for error, code in [(TimeoutError, "transport_timeout"), (ConnectionError, "connection_error"),
                            (OSError, "transport_error")]:
            with self.subTest(error=error):
                tool = Mock(side_effect=[error("private"), ["C003"]])
                wait = Mock()
                report = bridge.run_workflow(self.data, tool=tool, wait=wait)
                wait.assert_not_called()
                self.assertEqual(tool.call_count, 2)
                self.assertEqual(tool.call_args_list[-1], call("screen_creators", bridge.DEFAULTS))
                self.assertEqual(report.errors, [f"requests[1]/screen_creators {code}"])
                self.assertEqual(report.entries[0]["evidence"][0]["status"], "unknown")
                self.assertEqual(report.entries[0]["category"], "需补信息")
                self.assertIn("requests[2]/screen_creators/C003", str(report.entries))
                self.assertNotIn("private", str(report.entries) + str(report.errors))

    def test_plan_403_does_not_produce_business_rows_or_stop_next_query(self):
        self.data["requests"].insert(0, fixture()["requests"][2])
        tool = Mock(side_effect=[bridge.HttpError(403, "private"), ["C003"]])
        wait = Mock()
        report = bridge.run_workflow(self.data, tool=tool, wait=wait)
        wait.assert_not_called()
        self.assertEqual(tool.call_count, 2)
        self.assertEqual(report.errors, ["requests[1]/plan_invite_batch/P001 forbidden HTTP=403"])
        self.assertEqual([e["category"] for e in report.entries], ["越权拒绝", "可推进", "可推进"])
        self.assertEqual(report.entries[0]["evidence"][0]["http_status"], 403)
        self.assertNotIn("planned", str(report.entries))
        self.assertIn("requests[2]/screen_creators/C003", str(report.entries))

    def test_retry_date_seconds_and_recovery(self):
        tool = Mock(side_effect=[bridge.HttpError(429, "20"),
                                bridge.HttpError(429, "Tue, 01 Dec 2026 00:01:00 GMT"), ["C001"]])
        wait = Mock()
        report = bridge.run_workflow(self.data, tool=tool, wait=wait)
        self.assertEqual(wait.call_args_list, [call(20), call(40)])
        self.assertEqual(tool.call_count, 3)
        self.assertEqual(report.entries[-1]["category"], "可推进")
        self.assertEqual(len(report.errors), 2)

    def test_retry_limits(self):
        for delay, authorized, attempts in [("0", True, 3), ("35", True, 2), (61, True, 1),
                                            (None, True, 1), ("bad", True, 1), ("1", False, 1)]:
            with self.subTest(delay=delay, authorized=authorized):
                self.data["requests"][0]["authorized"] = authorized
                tool = Mock(side_effect=bridge.HttpError(429, delay))
                wait = Mock()
                report = bridge.run_workflow(self.data, tool=tool, wait=wait)
                self.assertEqual(wait.call_count, attempts - 1)
                self.assertEqual(tool.call_count, attempts)
                self.assertEqual(report.entries[0]["category"], "成本受限")
                if attempts > 1:
                    self.assertIn("rate_limited_retry ", report.errors[0])
                self.assertIn("rate_limited ", report.errors[-1])

    def test_auth_errors_and_parse_failure_are_isolated(self):
        self.data["requests"] *= 4
        tool = Mock(side_effect=[bridge.HttpError(401, "private"), bridge.HttpError(403, "private"),
                                 json.JSONDecodeError("private", "private", 0), ["next"]])
        wait = Mock()
        report = bridge.run_workflow(self.data, tool=tool, wait=wait)
        wait.assert_not_called()
        self.assertEqual([e["category"] for e in report.entries[:4]], ["越权拒绝", "越权拒绝", "需补信息", "可推进"])
        self.assertNotIn("private", str(report.errors) + str(report.entries))
        self.assertIn("next", report.markdown(self.data["checkedAt"]))

    def test_fixture_evidence_and_status_words(self):
        result = bridge.run_workflow(fixture())
        text = result.markdown(self.data["checkedAt"])
        self.assertEqual({e["category"] for e in result.entries}, set(bridge.CATEGORIES))
        for e in result.entries:
            self.assertEqual(set(e), {"category", "confidence", "blockers", "evidence", "recommended_next_action"})
        self.assertIn("T002 alignment_mismatch", "\n".join(result.errors))
        self.assertIn("invitationResults[5]/C006 missing_field", result.errors)
        self.assertIn("invitationResults[6] json_parse_error", result.errors)
        self.assertIn("invitationResults[7]/C005 | 可推进 | fixture / sent", text)
        self.assertIn("C004 | 可推进 | fixture / failed / drain_budget_exceeded", text)
        self.assertIn("需由服务端 Worker 重试原任务", text)
        self.assertNotIn("永久失败", text)
        for line in text.splitlines():
            if "已发送" in line:
                self.assertIn(" / sent / ", line)
        self.assertIn("queued / 已入队，尚未确认实际发送", text)
        self.assertNotIn("@", text + str(result.errors))

    def test_untrusted_text_and_illegal_request(self):
        self.data["requests"] = [{"tool":"plan_invite_batch", "params":{
            "projectId":"P001", "creatorIds":["C001"], "email":"private@example.invalid"}}]
        self.data["invitationResults"] = [
            {"creatorId":"private@example.invalid", "status":"failed", "reason":"private"},
            {"creatorId":"next", "status":"queued", "body":"private"}]
        tool = Mock()
        result = bridge.run_workflow(self.data, tool=tool)
        tool.assert_not_called()
        self.assertEqual([r["category"] for r in result.entries], ["越权拒绝", "需补信息", "可推进"])
        self.assertNotIn("private", str(result.entries) + str(result.errors))

    def test_plan_cannot_claim_delivery_and_never_retries(self):
        req = fixture()["requests"][2]
        req["params"]["creatorIds"] = ["C001", "C002", "C003"]
        req["authorized"] = True
        self.data["requests"] = [req]
        tool = Mock(return_value=[{"creatorId": cid, "status": status} for cid, status in
                                  zip(req["params"]["creatorIds"], ["sent", "queued", "planned"])])
        report = bridge.run_workflow(self.data, tool=tool)
        self.assertEqual([e["category"] for e in report.entries], ["需补信息", "需补信息", "需人确认"])
        self.assertNotIn("已发送", report.markdown(self.data["checkedAt"]))
        wait = Mock()
        tool = Mock(side_effect=bridge.HttpError(429, 0))
        bridge.run_workflow(self.data, tool=tool, wait=wait)
        tool.assert_called_once()
        wait.assert_not_called()

    def test_nonstandard_json_numbers_rejected(self):
        for value in ("NaN", "Infinity", "-Infinity"):
            with self.assertRaisesRegex(bridge.Issue, "json_parse_error"):
                bridge.decode(value)

    def test_whole_file_failure_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            for raw in (b'{"private":', b"{}", b"\xff"):
                path.write_bytes(raw)
                with redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(bridge.main(["--fixture", str(path), "--output-dir", tmp]), 2)
                content = (Path(tmp) / "report.md").read_text(encoding="utf-8")
                self.assertIn("检查中止", content)
                self.assertNotIn("private", err.getvalue() + content)
                self.assertIn("fixture ", (Path(tmp) / "errors.log").read_text(encoding="utf-8"))

    def test_cli_repeatable_and_synced(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            def run():
                self.assertEqual(bridge.main(["--output-dir", tmp]), 0)
                outputs = []
                for filename in ("report.md", "errors.log"):
                    data = (Path(tmp) / filename).read_bytes()
                    self.assertEqual(data, (Path(tmp) / "agent_bridge" / filename).read_bytes())
                    outputs.append(data)
                return outputs
            self.assertEqual(run(), run())


if __name__ == "__main__":
    unittest.main()
