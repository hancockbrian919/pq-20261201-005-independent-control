import unittest

from reviewguard.contract import Rejected
from tests.support import World


def relation(rid, pair, start, until=None, shop=None, services=None,
             relation="common-control", basis="合成机构合并主管登记"):
    scope = {}
    if shop is not None:
        scope["shop"] = shop
    if services is not None:
        scope["services"] = services
    body = {
        "id": rid, "organizations": list(pair), "relation": relation,
        "scope": scope, "effective_from": start, "basis": basis,
    }
    if until is not None:
        body["effective_until"] = until
    return body


class RelationLedgerTests(unittest.TestCase):
    def setUp(self):
        self.world = World(self)
        w = self.world
        for id_value, organization, role in (
            ("beta-check", "agency-beta", "intake"),
            ("north-judge", "panel-north", "adjudicator"),
            ("south-judge", "panel-south", "adjudicator"),
            ("east-judge", "panel-east", "adjudicator"),
            ("extra-investigator", "agency-beta", "investigator"),
        ):
            w.do("admin", "add-member", {"id": id_value, "organization": organization, "role": role})

    def test_register_requires_admin_independent_of_both_parties(self):
        w = self.world
        body = relation("merger", ("agency-beta", "panel-north"), w.at)
        w.reject("permissions", "north-judge", "register-relation", body)
        w.do("admin", "register-relation", body)
        # 管理员自身组织不能成为关系一方
        w.reject("independence", "admin", "register-relation",
                 relation("self-link", ("trust-desk", "panel-north"), w.at))
        # 重复编号必须走更正
        w.reject("duplicate", "admin", "register-relation",
                 relation("merger", ("agency-beta", "panel-north"), w.at))

    def test_relation_window_is_point_in_time_and_half_open(self):
        w = self.world
        w.do("admin", "register-relation",
             relation("window", ("agency-beta", "panel-north"), 200, 300))
        for moment, expected in ((199, True), (200, False), (299, False), (300, True)):
            result = w.do("admin", "independence-check", {
                "organizations": ["agency-beta", "panel-north"], "at": moment,
            })
            self.assertEqual(result["independent"], expected, moment)

    def test_correction_appends_version_and_keeps_full_history(self):
        w = self.world
        first = w.do("admin", "register-relation",
                     relation("changing", ("agency-beta", "panel-north"), 500))
        w.at += 10
        corrected = w.do("admin", "correct-relation", {
            "id": "changing", "expected": first["digest"], "state": "active",
            "scope": {"shop": "tea", "services": ["visit"]},
            "effective_from": 600, "basis": "追溯来件：共同控制仅自 600 起适用于到店服务",
        })
        self.assertEqual(corrected["version"], 2)
        record = w.do("admin", "relation", {"id": "changing"})
        self.assertEqual([row["version"] for row in record["versions"]], [1, 2])
        self.assertEqual(record["current"]["scope"], {"shop": "tea", "services": ["visit"]})
        # 旧版本仍可核对，且更正必须基于最新摘要
        w.reject("conflict", "admin", "correct-relation", {
            "id": "changing", "expected": "0" * 64, "state": "revoked",
            "scope": {}, "effective_from": 600, "basis": "x",
        })

    def test_service_scoped_link_only_blocks_matching_service(self):
        w = self.world
        w.do("admin", "register-relation", relation(
            "partial", ("agency-beta", "panel-north"), w.at, shop="tea", services=["visit"]))
        blocked = w.do("admin", "independence-check", {
            "organizations": ["agency-beta", "panel-north"], "at": w.at,
            "shop": "tea", "service": "visit",
        })
        self.assertFalse(blocked["independent"])
        other_service = w.do("admin", "independence-check", {
            "organizations": ["agency-beta", "panel-north"], "at": w.at,
            "shop": "tea", "service": "delivery",
        })
        self.assertTrue(other_service["independent"])
        other_shop = w.do("admin", "independence-check", {
            "organizations": ["agency-beta", "panel-north"], "at": w.at,
            "shop": "bread", "service": "visit",
        })
        self.assertTrue(other_shop["independent"])

    def test_revoked_relation_lifts_current_block_but_keeps_past_facts(self):
        w = self.world
        w.at = 100
        registered = w.do("admin", "register-relation",
                          relation("temporary", ("agency-beta", "panel-north"), 100, 400))
        self.assertFalse(w.do("admin", "independence-check", {
            "organizations": ["agency-beta", "panel-north"], "at": 200})["independent"])
        w.at = 500
        w.do("admin", "correct-relation", {
            "id": "temporary", "expected": registered["digest"], "state": "revoked",
            "scope": {}, "effective_from": 100, "effective_until": 400,
            "basis": "共同控制关系结束",
        })
        self.assertTrue(w.do("admin", "independence-check", {
            "organizations": ["agency-beta", "panel-north"], "at": 500})["independent"])
        self.assertFalse(w.do("admin", "independence-check", {
            "organizations": ["agency-beta", "panel-north"], "at": 200})["independent"])

    def test_independent_members_lists_who_can_take_over_now(self):
        w = self.world
        w.do("admin", "register-relation",
              relation("merge", ("agency-beta", "panel-north"), w.at))
        answer = w.do("admin", "independent-members", {
            "role": "adjudicator", "organization": "agency-beta",
        })
        eligible = {item["id"] for item in answer["eligible"]}
        blocked = {item["id"] for item in answer["blocked"]}
        self.assertEqual(blocked, {"north-judge"})
        self.assertEqual(eligible, {"judge", "appeal-judge", "south-judge", "east-judge"})


class MergerWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.world = World(self)
        w = self.world
        for id_value, organization, role in (
            ("beta-check", "agency-beta", "intake"),
            ("north-judge", "panel-north", "adjudicator"),
            ("south-judge", "panel-south", "adjudicator"),
            ("east-judge", "panel-east", "adjudicator"),
        ):
            w.do("admin", "add-member", {"id": id_value, "organization": organization, "role": role})

    def _review(self, suffix):
        w = self.world
        data = {
            "id": f"buy-{suffix}", "shop": "tea", "customer": f"cust-{suffix}",
            "service": "visit", "completed": w.at - 30,
        }
        w.do("order-feed", "register-delivery", data)
        return {
            "id": f"rev-{suffix}", "shop": "tea", "customer": f"cust-{suffix}",
            "service": "visit", "stars": 2, "comment": "合成到店服务评价",
            "observed": w.at, "delivery": data["id"],
        }

    def _cluster(self, prefix):
        """三条相似评价形成复核线索，返回中间一条作为案件目标。"""
        w = self.world
        entries = [self._review(f"{prefix}-{letter}") for letter in ("a", "b", "c")]
        batch = w.do("review-feed", "receive-batch", {"id": f"batch-{prefix}", "reviews": entries})
        return next(item for item in batch["items"] if item["id"] == f"rev-{prefix}-b")

    def _open_case(self, cid, review_id):
        return self.world.do("investigator", "open-case", {
            "id": cid, "shop": "tea", "reviews": [review_id],
            "purpose": "复核评价来源独立性",
        })

    def _proof(self, pid, cid, review_id, actor):
        w = self.world
        target = w.do("auditor", "show-review", {"review": review_id})
        return w.do(actor, "submit-evidence", {
            "id": pid, "case": cid, "review": review_id,
            "review_digest": target["fingerprint"], "kind": "source-disavowed",
            "observed": w.at, "note": "来源核验回报",
        })

    def _exclude(self, cid, opened, proof, review_id, judge):
        decisions = []
        for item in opened["evidence"]:
            decision = {"review": item["review"], "evidence": item["digest"],
                        "action": "retain", "basis": "legitimate", "note": "独立查核"}
            if item["review"] == review_id:
                decision.update(action="exclude", basis="verified-ineligible",
                                source=proof["digest"])
            decisions.append(decision)
        return self.world.do(judge, "rule-case", {"id": cid, "decisions": decisions})

    def test_merge_blocks_new_exclusion_while_pre_merge_decisions_remain_verifiable(self):
        w = self.world
        # 合并前：beta 核验、独立调查组织立案、north 裁决、south 复核申诉，分属独立组织
        received_one = self._cluster("one")
        case_one = self._open_case("case-one", received_one["id"])
        proof_one = self._proof("proof-one", "case-one", received_one["id"], "beta-check")
        ruling_one = self._exclude("case-one", case_one, proof_one, received_one["id"], "north-judge")
        w.at += 5
        appeal_one = w.do("review-feed", "submit-appeal", {
            "id": "appeal-one", "case": "case-one", "review": received_one["id"],
            "reason": "补充来源说明",
        })
        appeal_decision = {
            "id": appeal_one["id"], "original": ruling_one["digest"],
            "action": "uphold", "basis": "独立复核维持排除",
        }
        w.do("south-judge", "decide-appeal", appeal_decision)
        self.assertTrue(w.do("south-judge", "decide-appeal", appeal_decision)["replayed"])

        # 外包复核机构合并：核验方 agency-beta 与两个裁决面板实际归同一主管
        group = ("agency-beta", "panel-north", "panel-south")
        merge_at = w.at + 100
        links = []
        for i, left in enumerate(group):
            for right in group[i + 1:]:
                rid = f"link-{left}-{right}"
                w.do("admin", "register-relation", relation(rid, (left, right), merge_at))
                links.append(rid)
        w.at = merge_at + 1
        # 立案与核验在合并后仍可由相对商家、调查组织独立的编号办理
        received_two = self._cluster("two")
        case_two = self._open_case("case-two", received_two["id"])
        self.assertTrue(w.do("admin", "independence-check", {
            "organizations": ["agency-beta", "intake-audit"], "at": w.at})["independent"])
        proof_two = self._proof("proof-two", "case-two", received_two["id"], "beta-check")
        opened_two = w.do("investigator", "case", {"id": "case-two"})
        # 同属一个主管的 north/south 不能再用 beta 的核验开证排除：证据独立性在排除环节被拒
        w.reject("evidence", "north-judge", "rule-case",
                 self._decision_payload(opened_two, proof_two, received_two["id"]))
        w.reject("evidence", "south-judge", "rule-case",
                 self._decision_payload(opened_two, proof_two, received_two["id"]))
        # 在办决定等待独立依据：独立组织面板可以接手完成
        ruling_two = self._exclude("case-two", opened_two, proof_two, received_two["id"], "east-judge")
        self.assertFalse(ruling_two["replayed"])
        # 影响报告：合并前案件按办理时点仍可核，合并后案件由独立依据完成
        impact = w.do("auditor", "relation-impact", {"shop": "tea"})
        by_case = {item["case"]: item for item in impact["items"]}
        self.assertEqual(by_case["case-one"]["classification"], "verifiable")
        self.assertEqual(by_case["case-two"]["classification"], "verifiable")
        self.assertEqual(impact["verifiable"], ["case-one", "case-two"])
        self.assertEqual(impact["requires_resupport"], [])

        # 追溯更正：共同控制仅对到店（visit）服务成立，不回溯旧编号案件的办理时点
        for rid in links:
            head = w.do("admin", "relation", {"id": rid})["current"]
            w.do("admin", "correct-relation", {
                "id": rid, "expected": head["digest"], "state": "active",
                "scope": {"shop": "tea", "services": ["visit"]},
                "effective_from": w.at + 1,
                "basis": "追溯来件：共同控制仅自该时段起覆盖到店服务",
            })
        # 历史裁决在其办理时点仍满足独立性，影响报告保留可重新核实范围
        impact_after = w.do("auditor", "relation-impact", {"shop": "tea"})
        by_case_after = {item["case"]: item for item in impact_after["items"]}
        self.assertEqual(by_case_after["case-one"]["classification"], "verifiable")
        self.assertEqual(by_case_after["case-two"]["classification"], "verifiable")
        self.assertFalse(by_case_after["case-one"]["reverifiable_scope"]["failed"])
        # 推进到更正生效之后，查询现在能独立接手 beta 事项的裁决人
        w.at += 2
        handlers = w.do("admin", "independent-members", {
            "role": "adjudicator", "organization": "agency-beta",
            "shop": "tea", "service": "visit",
        })
        eligible = {item["id"] for item in handlers["eligible"]}
        blocked = {item["id"] for item in handlers["blocked"]}
        self.assertIn("east-judge", eligible)
        self.assertEqual(blocked, {"north-judge", "south-judge"})

    def _decision_payload(self, opened, proof, review_id):
        decisions = []
        for item in opened["evidence"]:
            decision = {"review": item["review"], "evidence": item["digest"],
                        "action": "retain", "basis": "legitimate", "note": "独立查核"}
            if item["review"] == review_id:
                decision.update(action="exclude", basis="verified-ineligible",
                                source=proof["digest"])
            decisions.append(decision)
        return {"id": opened["id"], "decisions": decisions}

    def test_retroactive_partial_window_marks_only_affected_history(self):
        w = self.world
        # 一条在关系登记前合法完成的裁决：beta 核验、north 裁决，当时相互独立
        received = self._cluster("early")
        case = self._open_case("early-case", received["id"])
        proof = self._proof("early-proof", "early-case", received["id"], "beta-check")
        self._exclude("early-case", case, proof, received["id"], "north-judge")
        decided_at = w.at
        # 迟到的来件：共同控制曾覆盖裁决时段，历史裁决变为需补证
        w.at += 50
        w.do("admin", "register-relation", relation(
            "retro", ("agency-beta", "panel-north"), decided_at - 1, decided_at + 1,
            shop="tea", services=["visit"], basis="迟到的主管关系来件"))
        impact = w.do("auditor", "relation-impact", {"shop": "tea"})
        item = next(row for row in impact["items"] if row["case"] == "early-case")
        self.assertEqual(item["classification"], "requires-resupport")
        self.assertIn("evidence-vs-adjudicator", item["reverifiable_scope"]["failed"])
        self.assertEqual(impact["requires_resupport"], ["early-case"])
        # 更正把窗口移出裁决时点后，历史记录按办理时点恢复可核
        current = w.do("admin", "relation", {"id": "retro"})["current"]
        w.do("admin", "correct-relation", {
            "id": "retro", "expected": current["digest"], "state": "active",
            "scope": {"shop": "tea", "services": ["visit"]},
            "effective_from": w.at, "basis": "复核后来件：共同控制实际更晚才成立",
        })
        impact = w.do("auditor", "relation-impact", {"shop": "tea"})
        item = next(row for row in impact["items"] if row["case"] == "early-case")
        self.assertEqual(item["classification"], "verifiable")

    def test_correction_limited_to_other_service_leaves_history_verifiable(self):
        w = self.world
        received = self._cluster("scoped")
        case = self._open_case("scoped-case", received["id"])
        proof = self._proof("scoped-proof", "scoped-case", received["id"], "beta-check")
        self._exclude("scoped-case", case, proof, received["id"], "north-judge")
        # 追溯关系仅覆盖另一个服务（catering），本案件的 visit 服务不在作用范围内
        w.at += 50
        w.do("admin", "register-relation", relation(
            "narrow", ("agency-beta", "panel-north"), w.at - 100,
            shop="tea", services=["catering"], basis="共同控制仅限餐饮配送服务"))
        impact = w.do("auditor", "relation-impact", {"shop": "tea"})
        item = next(row for row in impact["items"] if row["case"] == "scoped-case")
        self.assertEqual(item["classification"], "verifiable")
        # 但针对 catering 服务查询时，两组织确不独立
        self.assertFalse(w.do("admin", "independence-check", {
            "organizations": ["agency-beta", "panel-north"], "at": w.at,
            "shop": "tea", "service": "catering"})["independent"])

    def test_open_case_relying_on_now_common_control_is_blocked_until_independent_basis(self):
        w = self.world
        # 在办案件由内置调查组织立案，source-verification 团队开证，案件保持开放
        received = self._cluster("pending")
        case = self._open_case("pending-case", received["id"])
        self._proof("pending-proof", "pending-case", received["id"], "source-check")
        impact = w.do("auditor", "relation-impact", {"shop": "tea"})
        item = next(row for row in impact["items"] if row["case"] == "pending-case")
        self.assertEqual(item["classification"], "open")
        self.assertEqual(item["open_blockers"], [])
        # 核验组织事后与立案调查组织归同一主管：在办决定不能再依赖该共同控制
        w.at += 100
        w.do("admin", "register-relation", relation(
            "control-shift", ("source-verification", "intake-audit"), w.at))
        impact = w.do("auditor", "relation-impact", {"shop": "tea"})
        item = next(row for row in impact["items"] if row["case"] == "pending-case")
        self.assertEqual(item["classification"], "blocked")
        self.assertEqual(impact["blocked"], ["pending-case"])
        self.assertTrue(any(block["step"] == "evidence-vs-investigator"
                            for block in item["open_blockers"]))
        # 由仍独立的 beta 团队补充独立依据后，案件不再被阻断，可继续裁决
        fresh = self._proof("independent-proof", "pending-case", received["id"], "beta-check")
        opened = w.do("investigator", "case", {"id": "pending-case"})
        self._exclude("pending-case", opened, fresh, received["id"], "north-judge")
        impact = w.do("auditor", "relation-impact", {"shop": "tea"})
        item = next(row for row in impact["items"] if row["case"] == "pending-case")
        self.assertEqual(item["classification"], "verifiable")


if __name__ == "__main__":
    unittest.main()
