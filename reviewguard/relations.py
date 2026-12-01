"""由独立管理员登记的组织关系台账，支持按实际发生时点与作用范围核验独立性。

组织关系是带版本的事实：合并、主管变更等共同控制关系只在登记的生效区间和
作用范围内成立。更正以追加新版本的方式留痕，旧版本始终保留用于历史核对。
"""
import json

from .contract import (
    Rejected, array, choice, encode, fields, fingerprint, key, keys, number, require, sha, text,
)

RELATION_KINDS = ("common-control",)
RELATION_STATES = ("active", "revoked")
ALL_SERVICES = "*"
ALL_SHOPS = None


def _services(value):
    if value is None:
        return [ALL_SERVICES]
    if isinstance(value, str):
        value = [value]
    return keys(value, "作用服务", 1, 200)


def _window(body):
    start = number(body["effective_from"], "生效时刻")
    until = body.get("effective_until")
    if until is not None:
        until = number(until, "失效时刻", start + 1)
    return start, until


def _pair(left, right):
    left = key(left, "组织")
    right = key(right, "组织")
    require(left != right, "format", "共同控制关系须连接两个不同组织")
    return tuple(sorted((left, right)))


def _payload(body):
    fields(body, ("id", "organizations", "relation", "scope", "effective_from", "basis"),
           ("effective_until",))
    pair = _pair(*array(body["organizations"], "关系组织", 2, 2))
    relation = choice(body["relation"], RELATION_KINDS, "组织关系类别")
    scope = fields(body["scope"], (), ("shop", "services"))
    shop = key(scope["shop"], "作用商家") if scope.get("shop") is not None else ALL_SHOPS
    services = _services(scope.get("services"))
    start, until = _window(body)
    basis = text(body["basis"], "登记依据", 1000)
    data = {
        "id": key(body["id"], "组织关系"),
        "organizations": list(pair),
        "relation": relation,
        "scope": {"shop": shop, "services": services},
        "effective_from": start,
        "effective_until": until,
        "basis": basis,
    }
    return data


def _admin_independent(desk, actor, pair):
    require(actor.organization not in pair, "independence", "登记人须独立于关系双方组织")


def _store(desk, actor, at, data, version, supersedes, state):
    stamp = fingerprint({**data, "version": version, "state": state})
    desk.change(
        """INSERT INTO organization_relations
           (id,version,supersedes,organization_a,organization_b,relation,shop,services,
            effective_from,effective_until,state,recorded,registered_by,basis,body,digest)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        data["id"], version, supersedes, data["organizations"][0], data["organizations"][1],
        data["relation"], data["scope"]["shop"], encode(data["scope"]["services"]),
        data["effective_from"], data["effective_until"], state, at, actor.id,
        data["basis"], encode(data), stamp,
    )
    return stamp


def register(desk, actor, at, body):
    data = _payload(body)
    _admin_independent(desk, actor, data["organizations"])
    require(not desk.scalar("SELECT 1 FROM organization_relations WHERE id=?", data["id"]),
            "duplicate", "组织关系编号已登记，变更应办理更正")
    stamp = _store(desk, actor, at, data, 1, None, "active")
    desk.event(actor, at, "register-relation", data["id"], version=1,
               organizations=data["organizations"], relation=data["relation"],
               shop=data["scope"]["shop"], effective_from=data["effective_from"],
               effective_until=data["effective_until"], digest=stamp)
    return {"id": data["id"], "version": 1, "state": "active", "digest": stamp}


def correct(desk, actor, at, body):
    fields(body, ("id", "expected", "scope", "effective_from", "basis", "state"),
           ("effective_until",))
    id_value = key(body["id"], "组织关系")
    head = desk.row("SELECT * FROM organization_relations WHERE id=? ORDER BY version DESC LIMIT 1",
                    id_value)
    require(head is not None, "missing", "未登记组织关系")
    require(head["state"] == "active", "state", "已撤销的关系不能更正，应重新登记")
    require(sha(body["expected"], "原关系摘要") == head["digest"], "conflict",
            "更正未基于关系的最新版本")
    state = choice(body["state"], RELATION_STATES, "关系状态")
    merged = {
        "id": id_value,
        "organizations": [head["organization_a"], head["organization_b"]],
        "relation": head["relation"],
        "scope": body["scope"],
        "effective_from": body["effective_from"],
        "effective_until": body.get("effective_until"),
        "basis": body["basis"],
    }
    data = _payload(merged)
    _admin_independent(desk, actor, data["organizations"])
    require(at >= head["recorded"], "time", "更正时点不能早于原登记")
    start, until = data["effective_from"], data["effective_until"]
    require(until is None or until > start, "time", "生效区间须覆盖至少一个时刻")
    if state == "revoked":
        require(until is not None, "time", "撤销共同控制关系须标明控制结束时刻")
    version = head["version"] + 1
    stamp = _store(desk, actor, at, data, version, head["version"], state)
    desk.event(actor, at, "correct-relation", id_value, version=version, supersedes=head["version"],
               state=state, shop=data["scope"]["shop"], effective_from=start,
               effective_until=until, digest=stamp)
    return {"id": id_value, "version": version, "state": state, "digest": stamp}


def _versions(desk, id_value):
    rows = desk.rows("SELECT * FROM organization_relations WHERE id=? ORDER BY version", id_value)
    require(rows, "missing", "未登记组织关系")
    return rows


def _public(row):
    return {
        "id": row["id"], "version": row["version"], "supersedes": row["supersedes"],
        "organizations": [row["organization_a"], row["organization_b"]],
        "relation": row["relation"],
        "scope": {"shop": row["shop"], "services": json.loads(row["services"])},
        "effective_from": row["effective_from"], "effective_until": row["effective_until"],
        "state": row["state"], "recorded": row["recorded"], "registered_by": row["registered_by"],
        "basis": row["basis"], "digest": row["digest"],
    }


def show(desk, actor, _at, body):
    fields(body, ("id",))
    rows = [_public(row) for row in _versions(desk, key(body["id"], "组织关系"))]
    return {"id": body["id"], "versions": rows, "current": rows[-1]}


def _latest_rows(desk):
    """每个关系只看最新版本：历史版本保留供核对，不参与现行/时点判断。"""
    return desk.rows("""
        SELECT r.* FROM organization_relations r
        JOIN (SELECT id,MAX(version) AS version FROM organization_relations GROUP BY id) h
        ON h.id=r.id AND h.version=r.version
    """)


def _covers(row, shop, service, at):
    if not (row["effective_from"] <= at
            and (row["effective_until"] is None or at < row["effective_until"])):
        return False
    if row["shop"] is not None and shop is not None and row["shop"] != shop:
        return False
    services = json.loads(row["services"])
    if ALL_SERVICES not in services and service is not None and service not in services:
        return False
    return True


def controlling_links(desk, left, right, at, shop=None, service=None):
    """返回在指定时点、范围上使两个组织处于共同控制的现行关系。"""
    if left == right:
        return [{"direct": True}]
    pair = tuple(sorted((left, right)))
    links = []
    for row in _latest_rows(desk):
        if (row["organization_a"], row["organization_b"]) != pair:
            continue
        if _covers(row, shop, service, at):
            links.append(_public(row))
    return links


def assert_independent(desk, actor, organization, at, shop=None, service=None, context=None):
    """按实际发生时点和作用范围核验经办组织是否独立于被比较组织。"""
    links = controlling_links(desk, actor.organization, organization, at, shop, service)
    if links:
        message = "该事项需由独立组织办理"
        if context:
            message = f"{context}在该时点与作用范围内不满足独立性要求"
        raise Rejected("independence", message)


def check(desk, actor, at, body):
    fields(body, ("organizations", "at"), ("shop", "service"))
    pair = _pair(*array(body["organizations"], "关系组织", 2, 2))
    moment = number(body["at"], "核验时刻")
    shop = key(body["shop"], "作用商家") if body.get("shop") is not None else None
    service = key(body["service"], "作用服务") if body.get("service") is not None else None
    links = controlling_links(desk, pair[0], pair[1], moment, shop, service)
    return {
        "organizations": list(pair), "at": moment, "shop": shop, "service": service,
        "independent": not links, "relations": links,
    }


def relations_page(desk, actor, at, body):
    fields(body, (), ("shop", "organization", "at", "after", "limit"))
    after = key(body["after"], "关系游标") if "after" in body else ""
    limit = number(body.get("limit", 30), "页长", 1, 100)
    rows = _latest_rows(desk)
    organization = key(body["organization"], "组织") if body.get("organization") is not None else None
    shop = key(body["shop"], "作用商家") if body.get("shop") is not None else None
    moment = number(body["at"], "核验时刻") if "at" in body else None
    service = key(body["service"], "作用服务") if body.get("service") is not None else None
    items = []
    for row in rows:
        if row["id"] <= after:
            continue
        if organization is not None and organization not in (row["organization_a"], row["organization_b"]):
            continue
        if shop is not None and row["shop"] is not None and row["shop"] != shop:
            continue
        if moment is not None and not _covers(row, shop, service, moment):
            continue
        items.append(_public(row))
        if len(items) == limit + 1:
            break
    return {"items": items[:limit], "next": items[limit-1]["id"] if len(items) > limit else None}


def independent_members(desk, actor, at, body):
    fields(body, ("role", "organization"), ("shop", "service", "limit"))
    role = choice(body["role"], ("intake", "investigator", "adjudicator", "auditor"), "角色")
    target = key(body["organization"], "被比较组织")
    shop = key(body["shop"], "作用商家") if body.get("shop") is not None else None
    service = key(body["service"], "作用服务") if body.get("service") is not None else None
    limit = number(body.get("limit", 100), "页长", 1, 200)
    members = desk.rows("SELECT * FROM members WHERE active=1 AND role=? ORDER BY id", role)
    eligible, blocked = [], []
    for member in members:
        if shop is not None and member["shop"] is not None and member["shop"] != shop:
            continue
        links = controlling_links(desk, member["organization"], target, at, shop, service)
        entry = {"id": member["id"], "organization": member["organization"], "shop": member["shop"]}
        (blocked if links else eligible).append({**entry, "relations": links})
    return {"role": role, "organization": target, "at": at, "shop": shop, "service": service,
            "eligible": eligible[:limit], "blocked": blocked,
            "next": eligible[limit]["id"] if len(eligible) > limit else None}


def _member_org(desk, member_id):
    return desk.member(member_id)["organization"]


def _review_service(desk, review_id):
    return desk.scalar("SELECT service FROM reviews WHERE id=?", review_id)


def _pair_check(desk, left, right, at, shop, service):
    links = controlling_links(desk, left, right, at, shop, service)
    return {"independent": not links, "relations": [link["id"] for link in links]}


def impact(desk, actor, at, body):
    """按各事项实际办理时点重算独立性，区分需补证与仍可核的历史记录。"""
    fields(body, ("shop",), ("after", "limit"))
    shop = desk.shop(body["shop"])
    after = key(body["after"], "案件游标") if "after" in body else ""
    limit = number(body.get("limit", 30), "页长", 1, 100)
    cases = desk.rows("SELECT * FROM cases WHERE shop=? AND id>? ORDER BY id LIMIT ?",
                      shop["id"], after, limit + 1)
    merchant_org = shop["organization"]
    findings = []
    for case in cases:
        reviews = desk.rows("SELECT * FROM case_reviews WHERE case_id=? ORDER BY review", case["id"])
        ruling = desk.row("SELECT * FROM case_rulings WHERE case_id=?", case["id"])
        appeal = desk.row("SELECT * FROM appeals WHERE case_id=? LIMIT 1", case["id"])
        opener_org = _member_org(desk, case["opened_by"])
        checks = []
        open_blockers = []
        if case["status"] == "open":
            current = _pair_check(desk, opener_org, merchant_org, at, shop["id"], None)
            if not current["independent"]:
                open_blockers.append({"step": "open-case", "at": at, **current})
        opening = _pair_check(desk, opener_org, merchant_org, case["opened"], shop["id"], None)
        checks.append({"step": "open-case", "at": case["opened"], **opening})
        verifiable = [opening["independent"]]
        active_proof_orgs = set()
        if ruling is not None:
            judge_org = _member_org(desk, ruling["decided_by"])
            judge_check = _pair_check(desk, judge_org, merchant_org, ruling["decided"], shop["id"], None)
            judge_opener = _pair_check(desk, judge_org, opener_org, ruling["decided"], shop["id"], None)
            checks.extend([
                {"step": "rule-case-vs-shop", "at": ruling["decided"], **judge_check},
                {"step": "rule-case-vs-investigator", "at": ruling["decided"], **judge_opener},
            ])
            verifiable.extend([judge_check["independent"], judge_opener["independent"]])
        proof_rows = desk.rows(
            "SELECT * FROM case_evidence WHERE case_id=? AND withdrawn IS NULL ORDER BY id", case["id"])
        for proof in proof_rows:
            proof_org = _member_org(desk, proof["author"])
            service = _review_service(desk, proof["review"])
            vs_shop = _pair_check(desk, proof_org, merchant_org, proof["recorded"],
                                  shop["id"], service)
            vs_opener = _pair_check(desk, proof_org, opener_org, proof["recorded"],
                                    shop["id"], service)
            checks.extend([
                {"step": "evidence-vs-shop", "at": proof["recorded"], "evidence": proof["id"],
                 "service": service, **vs_shop},
                {"step": "evidence-vs-investigator", "at": proof["recorded"], "evidence": proof["id"],
                 "service": service, **vs_opener},
            ])
            verifiable.extend([vs_shop["independent"], vs_opener["independent"]])
            active_proof_orgs.add(proof_org)
            if case["status"] == "open":
                now_shop = _pair_check(desk, proof_org, merchant_org, at, shop["id"], service)
                now_opener = _pair_check(desk, proof_org, opener_org, at, shop["id"], service)
                if not now_shop["independent"]:
                    open_blockers.append({"step": "evidence-vs-shop", "at": at,
                                          "evidence": proof["id"], **now_shop})
                if not now_opener["independent"]:
                    open_blockers.append({"step": "evidence-vs-investigator", "at": at,
                                          "evidence": proof["id"], **now_opener})
            if ruling is not None:
                judge_org = _member_org(desk, ruling["decided_by"])
                vs_judge = _pair_check(desk, proof_org, judge_org, ruling["decided"],
                                       shop["id"], service)
                checks.append({"step": "evidence-vs-adjudicator", "at": ruling["decided"],
                               "evidence": proof["id"], "service": service, **vs_judge})
                verifiable.append(vs_judge["independent"])
        if appeal is not None and appeal["decided"] is not None:
            appeal_org = _member_org(desk, appeal["decided_by"])
            compared = [merchant_org, opener_org, _member_org(desk, appeal["opened_by"])]
            if ruling is not None:
                compared.append(_member_org(desk, ruling["decided_by"]))
            for other in dict.fromkeys(compared):
                outcome = _pair_check(desk, appeal_org, other, appeal["decided"], shop["id"], None)
                checks.append({"step": "appeal-decision", "at": appeal["decided"],
                               "against_organization": other, **outcome})
                verifiable.append(outcome["independent"])
        if case["status"] == "open":
            classification = "blocked" if open_blockers else "open"
        else:
            classification = "verifiable" if all(verifiable) else "requires-resupport"
        findings.append({
            "case": case["id"], "status": case["status"], "opened": case["opened"],
            "closed": case["closed"], "reviews": [row["review"] for row in reviews],
            "classification": classification,
            "open_blockers": open_blockers,
            "reverifiable_scope": {
                "steps": [item["step"] for item in checks if item["independent"]],
                "failed": [item["step"] for item in checks if not item["independent"]],
            },
            "checks": checks,
        })
    page = findings[:limit]
    return {"shop": shop["id"], "at": at, "items": page,
            "next": page[-1]["case"] if len(findings) > limit else None,
            "requires_resupport": [item["case"] for item in page
                                   if item["classification"] == "requires-resupport"],
            "verifiable": [item["case"] for item in page
                           if item["classification"] == "verifiable"],
            "blocked": [item["case"] for item in page if item["classification"] == "blocked"]}
