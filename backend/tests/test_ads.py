"""广告承诺与播出核单域场景测试（真实 FastAPI TestClient + 全新 SQLite）。

覆盖题面要求：
* 12 个不相邻广告块 / 10:00 排单 / 11:00 换稿 / 11:55 试听 12 个工作单位；
  临播绑定只做 12 单位，制单绑定对照测算 24（12 作废 + 12 重做）。
* 合同金额核对：120 元 3 次、每次 40；两次合格一次中断 → 80/40；
  补播继承权益、再中断不累计、补播成功后 120；原失败事实不删除。
* 邻接竞争类别复检（移走中间广告 → 冲突；移回 / 补入节目 → 解除）。
* 同合同两人占最后一次权益 → 唯一占用拒绝。
* 同素材改文件名 → 内容哈希与最终音源不变。
* 节目超时撤广告 → 缺口与补播协商待办。
* 放错素材 / 窗口不符 → 待核且规则不允许确认；90% 完整度按合同规则可确认；
  播放中客户换稿 → 事实快照引用旧素材、已完成试听被找出重做。
* 开播门禁：审看 + 客户签认 + 最终试听一致 + 邻接合法。
"""

import os

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("NEWSROOM_DB", "/tmp/placeholder-ads.db")

from app.main import create_app  # noqa: E402


def h(token: str) -> dict:
    return {"X-Token": token}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    path = str(tmp_path / "ads-test.db")
    monkeypatch.setenv("NEWSROOM_DB", path)
    with TestClient(create_app()) as c:
        yield c


def ads(c, token="prod-token"):
    r = c.get("/api/ads/state", headers=h(token))
    assert r.status_code == 200, r.text
    return r.json()


def audition_id(st, slot_id: str) -> int:
    a = next(a for a in st["auditions"] if a["slot_id"] == slot_id)
    return a["id"]


def advance_slot(c, st, slot_id: str, token="dir1-token"):
    aid = audition_id(st, slot_id)
    r = c.post(f"/api/ads/auditions/{aid}/advance", headers=h(token), json={"units": 1})
    assert r.status_code == 200, r.text
    return r.json()


def resolve_slot(c, st, slot_id: str, token="dir1-token"):
    r = c.post("/api/ads/auditions/resolve", headers=h(token), json={"slot_ids": [slot_id]})
    assert r.status_code == 200, r.text
    return r.json()


def set_clock(c, sec: int, token="dir1-token"):
    r = c.post("/api/ads/clock/set", headers=h(token), json={"sec": sec})
    assert r.status_code == 200, r.text


def ct_account(st, cid: str) -> dict:
    return next(c["accounting"] for c in st["contracts"] if c["id"] == cid)


# ---------------------------------------------------------------- narrative
def test_seed_matches_the_12_slot_narrative_and_money_example(client):
    st = ads(client, "dir1-token")
    assert st["day_date"] == "2026-12-07"
    assert st["clock_sec"] == 10 * 3600
    assert st["protocol"] == "deferred"
    # 同一客户 12 条广告分处 12 个不相邻广告块
    main = [s for s in st["slots"] if s["id"].startswith("A0") or s["id"] in
            {f"A{i:02d}" for i in range(1, 13)}]
    main = [s for s in st["slots"] if s["contract_id"] == "CT-01" and s["kind"] == "ad"]
    assert len(main) == 12
    assert len({s["block_id"] for s in main}) == 12
    assert all(s["block_id"].startswith("B") and int(s["block_id"][1:]) <= 12 for s in main)
    wa = st["work_accounting"]
    assert wa["deferred"]["required_units"] == 12
    assert wa["deferred"]["done_units"] == 0 and wa["deferred"]["remaining_units"] == 12
    assert wa["lock_reference"] == {
        **wa["lock_reference"],
        "early_audited_units": 12, "redo_units_required": 12,
        "total_work_units": 24, "wasted_units": 12,
    } or wa["lock_reference"]["total_work_units"] == 24
    # 10:00 旧素材已合格（审看签名 + 客户签认 + active）
    old = next(m for m in st["materials"] if m["id"] == "M-MILK-OLD")
    new = next(m for m in st["materials"] if m["id"] == "M-MILK-NEW")
    assert old["review_status"] == "approved" and old["client_status"] == "signed"
    assert old["lifecycle"] == "active" and old["review_signature_ok"]
    # 新稿两份都自带审看签名，但 10:00 尚未客户签认、未启用
    assert new["review_status"] == "approved" and new["review_signature_ok"]
    assert new["client_status"] == "none" and new["lifecycle"] == "candidate"
    # 金额样例：120 元 3 次 × 40；两次合格一次中断待核 → 80 / 40
    a2 = ct_account(st, "CT-02")
    assert a2["purchased_count"] == 3 and a2["unit_value_yuan"] == 40
    assert a2["qualified_count"] == 2 and a2["pending_verify_count"] == 1
    assert a2["earned_yuan"] == 80 and a2["gap_count"] == 1 and a2["gap_value_yuan"] == 40
    # 初始邻接块无冲突（汽车-饮料-汽车被中间饮料隔开）
    assert st["summary"]["adjacency_violation_count"] == 0
    # 新角色可登录且令牌有效
    users = client.get("/api/users").json()["users"]
    roles = {u["role"] for u in users}
    assert {"sales", "reviewer", "verifier"} <= roles
    main_state = client.get("/api/state", headers=h("verify-token")).json()
    assert "ads" in main_state and main_state["ads"]["clock_sec"] == 36000


def test_deferred_binding_12_units_after_1100_change_and_1155_audition(client):
    # 10:00 状态下直接开播被门禁拒绝（未试听）
    r = client.post("/api/ads/playback/start", headers=h("dir1-token"),
                    json={"slot_id": "A01"})
    assert r.status_code == 409 and "试听" in r.json()["detail"]

    # 11:00 客户批准新稿并停旧（审看员/销售可操作）
    set_clock(client, 11 * 3600, "review-token")
    r = client.post("/api/ads/materials/M-MILK-NEW/client-approve",
                    headers=h("review-token"), json={"signer": "星辰乳业 周敏"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stopped_material_ids"] == ["M-MILK-OLD"]
    # 12 条主广告在临播前尚未试听，因此换稿不产生重做工单
    assert body["redo_auditions"] == []
    st = ads(client)
    assert next(m for m in st["materials"] if m["id"] == "M-MILK-NEW")["lifecycle"] == "active"
    assert next(m for m in st["materials"] if m["id"] == "M-MILK-OLD")["lifecycle"] == "stopped"
    a01 = next(s for s in st["slots"] if s["id"] == "A01")
    assert a01["resolved_material"]["id"] == "M-MILK-NEW"

    # 11:55 才开始最终试听：解析 + 逐条推进 12 个工作单位
    set_clock(client, 11 * 3600 + 55 * 60)
    r = client.post("/api/ads/auditions/resolve", headers=h("dir1-token"), json={})
    assert r.status_code == 200, r.text
    main_ids = {f"A{i:02d}" for i in range(1, 13)}
    resolved_main = [x for x in r.json()["resolved"] if x["slot_id"] in main_ids]
    assert len(resolved_main) == 12
    # 逐条推进（每条 1 单位），而不是一次假装完成
    st = ads(client)
    for i in range(1, 13):
        sid = f"A{i:02d}"
        aid = audition_id(st, sid)
        rr = client.post(f"/api/ads/auditions/{aid}/advance", headers=h("dir1-token"),
                         json={"units": 1})
        assert rr.status_code == 200, rr.text
        assert rr.json()["completed"] is True
    st = ads(client)
    wa = st["work_accounting"]["deferred"]
    assert wa["done_units"] == 12 and wa["remaining_units"] == 0 and wa["completed_slots"] == 12
    # 采用路线总共只花 12 单位；对照制单绑定为 24（12 作废）
    assert st["work_accounting"]["deferred"]["total_work_units"] == 12
    assert st["work_accounting"]["lock_reference"]["total_work_units"] == 24

    # 模拟音频不得缩短：新稿 WAV 实际时长就是合同固定 30 秒
    wav = client.get("/api/ads/audio/M-MILK-NEW/tone.wav", headers=h("dir1-token"))
    assert wav.status_code == 200
    import io
    import wave
    with wave.open(io.BytesIO(wav.content), "rb") as w:
        assert w.getframerate() == 22050
        assert abs(w.getnframes() / w.getframerate() - 30.0) < 0.05
    # 无令牌不能取音源
    assert client.get("/api/ads/audio/M-MILK-NEW/tone.wav").status_code == 401


# ---------------------------------------------------------------- money / makeup
def test_money_80_40_verify_reject_then_makeup_fails_again_then_succeeds(client):
    st = ads(client)
    pending = next(p for p in st["verifications"] if p["slot_id"] == "A-HX-3")
    pid = pending["id"]
    # 严格合同（min_ratio=1.0）下，核单员不能把 15/30 半播确认为合格
    r = client.post(f"/api/ads/verifications/{pid}/decide", headers=h("verify-token"),
                    json={"decision": "confirmed"})
    assert r.status_code == 409 and "完整性规则" in r.json()["detail"]
    # 核单员驳回 → 缺口 40 元，补播待办生成
    r = client.post(f"/api/ads/verifications/{pid}/decide", headers=h("verify-token"),
                    json={"decision": "rejected", "note": "半播且中断，不计次数"})
    assert r.status_code == 200, r.text
    st = ads(client)
    assert ct_account(st, "CT-02")["earned_yuan"] == 80
    assert ct_account(st, "CT-02")["gap_value_yuan"] == 40
    assert any("CT-02" in t["text"] and "补播" in t["text"] for t in st["todos"])

    # 未记录客户同意不能排补播
    r = client.post("/api/ads/makeups", headers=h("sales-token"), json={
        "contract_id": "CT-02", "entitlement_id": "CT-02-E3", "block_id": "B50",
        "reason": "原第 3 次中断，协商补播", "client_agreed": False})
    assert r.status_code == 409
    # 客户同意 → 补播另占 B50 新时段，继承 CT-02-E3
    r = client.post("/api/ads/makeups", headers=h("sales-token"), json={
        "contract_id": "CT-02", "entitlement_id": "CT-02-E3", "block_id": "B50",
        "reason": "客户同意在午间窗口补播第 3 次", "client_agreed": True,
        "client_note": "恒信李铎邮件确认"})
    assert r.status_code == 200, r.text
    mk_slot = r.json()["slot_id"]
    mk_id = r.json()["makeup_id"]
    st = ads(client)
    mk = next(m for m in st["makeups"] if m["id"] == mk_id)
    assert mk["status"] == "scheduled" and mk["slot_id"] == mk_slot
    ms = next(s for s in st["slots"] if s["id"] == mk_slot)
    assert ms["entitlement_id"] == "CT-02-E3" and ms["makeup_id"] == mk_id

    # 补播准备 + 试听 1 单位
    resolve_slot(client, st, mk_slot)
    st = ads(client)
    advance_slot(client, st, mk_slot)
    # 第一次补播再次中断 15 秒 → 待核 → 驳回；仍只有 2 次合格、80 元
    set_clock(client, 12 * 3600 + 40 * 60)
    r = client.post("/api/ads/playback/start", headers=h("dir1-token"),
                    json={"slot_id": mk_slot})
    assert r.status_code == 200, r.text
    mp_id = r.json()["playback_id"]
    r = client.post(f"/api/ads/playback/{mp_id}/stop", headers=h("dir1-token"),
                    json={"played_sec": 15, "note": "补播再次中断"})
    assert r.status_code == 200, r.text
    assert r.json()["result"] == "interrupted" and r.json()["verify_status"] == "pending"
    st = ads(client)
    mp = next(p for p in st["verifications"] if p["id"] == mp_id)
    client.post(f"/api/ads/verifications/{mp_id}/decide", headers=h("verify-token"),
                json={"decision": "rejected"})
    st = ads(client)
    assert ct_account(st, "CT-02")["qualified_count"] == 2
    assert ct_account(st, "CT-02")["earned_yuan"] == 80

    # 第二次补播（新块 B51 新时段，仍继承同一权益）完整播出 → 自动合格 → 3/3 = 120
    r = client.post("/api/ads/makeups", headers=h("sales-token"), json={
        "contract_id": "CT-02", "entitlement_id": "CT-02-E3", "block_id": "B51",
        "reason": "首次补播再中断，客户同意再补一次", "client_agreed": True})
    assert r.status_code == 200, r.text
    mk_slot2 = r.json()["slot_id"]
    st = ads(client)
    resolve_slot(client, st, mk_slot2)
    st = ads(client)
    advance_slot(client, st, mk_slot2)
    set_clock(client, 12 * 3600 + 45 * 60)
    r = client.post("/api/ads/playback/start", headers=h("dir1-token"),
                    json={"slot_id": mk_slot2})
    assert r.status_code == 200, r.text
    mp2 = r.json()["playback_id"]
    r = client.post(f"/api/ads/playback/{mp2}/stop", headers=h("dir1-token"), json={})
    assert r.status_code == 200, r.text
    assert r.json()["result"] == "complete"
    assert r.json()["verify_status"] == "auto_confirmed"
    st = ads(client)
    a2 = ct_account(st, "CT-02")
    assert a2["qualified_count"] == 3 and a2["earned_yuan"] == 120 and a2["gap_count"] == 0
    # 原失败事实 A-HX-3（pid）与第一次补播失败事实都保留
    pids = {p["id"] for p in st["playbacks"]}
    assert pid in pids and mp_id in pids and mp2 in pids
    orig = next(p for p in st["playbacks"] if p["id"] == pid)
    assert orig["result"] == "interrupted" and orig["verify_status"] == "rejected"


# ---------------------------------------------------------------- adjacency / booking / rename
def test_adjacency_recheck_move_and_program_insert_and_double_booking_and_rename(client):
    st = ads(client)
    # 移走中间饮料广告 A-ADJ-2 到备用块 B80 → B30 内两汽车相邻冲突
    r = client.post("/api/ads/slots/move", headers=h("prod-token"),
                   json={"slot_id": "A-ADJ-2", "block_id": "B80"})
    assert r.status_code == 200, r.text
    violations = r.json()["violations"]["new_block"]  # B80 只有饮料，无冲突
    assert violations == []
    st = ads(client)
    b30 = next(b for b in st["blocks"] if b["id"] == "B30")
    assert len(b30["violations"]) == 1
    v = b30["violations"][0]
    assert set(v["slot_ids"]) == {"A-ADJ-1", "A-ADJ-3"} and v["category"] == "汽车"
    # 冲突未解除时不能开播其中一条
    resolve_slot(client, st, "A-ADJ-1")
    st = ads(client)
    advance_slot(client, st, "A-ADJ-1")
    r = client.post("/api/ads/playback/start", headers=h("dir1-token"),
                    json={"slot_id": "A-ADJ-1"})
    assert r.status_code == 409 and "相邻竞争类别冲突" in r.json()["detail"]

    # 在 B30 两汽车之间补入节目段 → 物理不再相邻，冲突解除（补入节目也复检）
    r = client.post("/api/ads/blocks/B30/insert-program", headers=h("prod-token"),
                   json={"title": "路况播报（节目插入）", "position": 1})
    assert r.status_code == 200, r.text
    assert r.json()["violations"] == []
    st = ads(client)
    assert next(b for b in st["blocks"] if b["id"] == "B30")["violations"] == []

    # 把中间广告移回 B30（插到中间）→ 汽车/饮料/汽车 恢复无冲突
    r = client.post("/api/ads/slots/move", headers=h("prod-token"),
                   json={"slot_id": "A-ADJ-2", "block_id": "B30", "position": 1})
    assert r.status_code == 200, r.text
    assert r.json()["violations"]["new_block"] == []

    # 同合同两人占最后一次权益 CT-06-E3：sales-1 先占，sales-2 再占被拒
    r1 = client.post("/api/ads/slots", headers=h("sales-token"),
                     json={"block_id": "B80", "contract_id": "CT-06", "entitlement_no": 3})
    assert r1.status_code == 200, r1.text
    r2 = client.post("/api/ads/slots", headers=h("sales2-token"),
                     json={"block_id": "B80", "contract_id": "CT-06", "entitlement_no": 3})
    assert r2.status_code == 409 and "已被广告段" in r2.json()["detail"]
    st = ads(client)
    occupied = [s for s in st["slots"] if s["entitlement_id"] == "CT-06-E3"
                and s["status"] in ("proposed", "placed", "playing")]
    assert len(occupied) == 1
    # 销售不能调序（仅制片）
    r = client.post("/api/ads/slots/reorder", headers=h("sales-token"),
                    json={"block_id": "B30", "ordered_slot_ids": ["A-ADJ-1", "A-PLACEHOLDER"]})
    assert r.status_code == 403

    # 同素材改文件名：哈希与音源内容不变
    st = ads(client)
    drink = next(m for m in st["materials"] if m["id"] == "M-DRINK")
    old_hash = drink["content_hash"]
    old_wav = client.get("/api/ads/audio/M-DRINK/tone.wav", headers=h("review-token")).content
    r = client.post("/api/ads/materials/M-DRINK/rename", headers=h("sales-token"),
                    json={"file_name": "绿洲气泡水_20s_客户改文件名.wav"})
    assert r.status_code == 200, r.text
    assert r.json()["content_hash"] == old_hash
    st = ads(client)
    drink2 = next(m for m in st["materials"] if m["id"] == "M-DRINK")
    assert drink2["file_name"] == "绿洲气泡水_20s_客户改文件名.wav"
    assert drink2["content_hash"] == old_hash
    new_wav = client.get("/api/ads/audio/M-DRINK/tone.wav", headers=h("review-token")).content
    assert new_wav == old_wav  # 同一内容音源


# ---------------------------------------------------------------- overrun
def test_program_overrun_withdraw_creates_gap_and_makeup_todo(client):
    st = ads(client)
    ovr_slot = next(s for s in st["slots"] if s["id"] == "A-OVR")
    assert ovr_slot["status"] == "placed"
    r = client.post("/api/ads/blocks/B40/overrun-withdraw", headers=h("prod-token"),
                    json={"reason": "主节目 S08 超时累计，12:10 广告块被吞"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert [w["slot_id"] for w in body["withdrawn"]] == ["A-OVR"]
    assert len(body["makeup_ids"]) == 1
    st = ads(client)
    ovr = next(s for s in st["slots"] if s["id"] == "A-OVR")
    assert ovr["status"] == "removed" and "超时" in ovr["removal_reason"]
    # CT-03 第 1 次权益形成缺口 + 补播协商单（requested，待客户同意）
    a3 = ct_account(st, "CT-03")
    assert a3["gap_count"] >= 1
    mk = next(m for m in st["makeups"] if m["id"] in body["makeup_ids"])
    assert mk["status"] == "requested" and mk["client_agreed"] == 0
    assert any("A-OVR" in t["text"] and "补播协商" in t["text"] for t in st["todos"])
    # 撤下后不能再开播
    r = client.post("/api/ads/playback/start", headers=h("dir1-token"),
                    json={"slot_id": "A-OVR"})
    assert r.status_code == 409


# ---------------------------------------------------------------- playback verdicts
def test_wrong_material_window_mismatch_lenient_rule_and_midplay_change(client):
    # --- 放错素材：A-WRONG（CT-06 华灯）试听正确素材后，开播却喂恒信素材 ---
    st = ads(client)
    resolve_slot(client, st, "A-WRONG")
    st = ads(client)
    advance_slot(client, st, "A-WRONG")
    set_clock(client, 21 * 3600)
    r = client.post("/api/ads/playback/start", headers=h("dir1-token"),
                    json={"slot_id": "A-WRONG", "material_id": "M-HX-1"})
    assert r.status_code == 200, r.text
    pid_wrong = r.json()["playback_id"]
    r = client.post(f"/api/ads/playback/{pid_wrong}/stop", headers=h("dir1-token"), json={})
    assert r.status_code == 200, r.text
    assert r.json()["result"] == "wrong_material"
    assert r.json()["rule_eligible"] is False
    st = ads(client)
    p = next(p for p in st["playbacks"] if p["id"] == pid_wrong)
    assert p["material_match"] == 0 and p["verify_status"] == "pending"
    # 核单员不能确认错素材
    r = client.post(f"/api/ads/verifications/{pid_wrong}/decide",
                    headers=h("verify-token"), json={"decision": "confirmed"})
    assert r.status_code == 409
    client.post(f"/api/ads/verifications/{pid_wrong}/decide",
                headers=h("verify-token"), json={"decision": "rejected"})
    st = ads(client)
    assert ct_account(st, "CT-06")["qualified_count"] == 0

    # --- 窗口不符：A-WIN（CT-10 窗口 08:00–10:00）在 15:00 播完整 20s ---
    st = ads(client)
    resolve_slot(client, st, "A-WIN")
    st = ads(client)
    advance_slot(client, st, "A-WIN")
    set_clock(client, 15 * 3600)
    r = client.post("/api/ads/playback/start", headers=h("dir1-token"),
                    json={"slot_id": "A-WIN"})
    pid_win = r.json()["playback_id"]
    r = client.post(f"/api/ads/playback/{pid_win}/stop", headers=h("dir1-token"), json={})
    assert r.json()["result"] == "window_mismatch"
    assert r.json()["rule_eligible"] is False
    client.post(f"/api/ads/verifications/{pid_win}/decide",
                headers=h("verify-token"), json={"decision": "rejected"})

    # --- 合同允许 90% 完整度：A-NEAR 播 27/30 → 待核但规则可确认 → 核单员确认合格 ---
    st = ads(client)
    resolve_slot(client, st, "A-NEAR")
    st = ads(client)
    advance_slot(client, st, "A-NEAR")
    set_clock(client, 19 * 3600 + 10 * 60)
    r = client.post("/api/ads/playback/start", headers=h("dir1-token"),
                    json={"slot_id": "A-NEAR"})
    pid_near = r.json()["playback_id"]
    r = client.post(f"/api/ads/playback/{pid_near}/stop", headers=h("dir1-token"),
                    json={"played_sec": 27})
    assert r.json()["result"] == "interrupted"
    assert r.json()["rule_eligible"] is True  # 0.9 >= 合同 min_ratio 0.9
    r = client.post(f"/api/ads/verifications/{pid_near}/decide",
                    headers=h("verify-token"),
                    json={"decision": "confirmed", "note": "达到合同允许的 90% 完整规则"})
    assert r.status_code == 200, r.text
    st = ads(client)
    assert ct_account(st, "CT-03")["qualified_count"] == 1
    assert ct_account(st, "CT-03")["earned_yuan"] == 30

    # --- 播放中客户换稿：A-LIVE 用 v1 开播，播出中登记/审看/客户批准 v2 ---
    st = ads(client)
    resolve_slot(client, st, "A-LIVE")
    st = ads(client)
    advance_slot(client, st, "A-LIVE")
    set_clock(client, 20 * 3600)
    r = client.post("/api/ads/playback/start", headers=h("dir1-token"),
                    json={"slot_id": "A-LIVE"})
    assert r.status_code == 200, r.text
    pid_live = r.json()["playback_id"]
    # 播放进行中客户换稿（新素材登记 → 审看签名 → 客户签认启用并停旧）
    r = client.post("/api/ads/materials/register", headers=h("review-token"), json={
        "contract_id": "CT-08", "version_label": "v2 播放中换稿",
        "file_name": "悦动运动饮料_30s_v2_换稿.wav", "freq": 659.25})
    assert r.status_code == 200, r.text
    m2 = r.json()["material_id"]
    r = client.post(f"/api/ads/materials/{m2}/review", headers=h("review-token"),
                    json={"approved": True, "note": "播放中到达的新稿，审看签名"})
    assert r.status_code == 200
    r = client.post(f"/api/ads/materials/{m2}/client-approve", headers=h("review-token"),
                    json={"signer": "悦动饮料 姚动"})
    assert r.status_code == 200, r.text
    redo_slots = {x["slot_id"] for x in r.json()["redo_auditions"]}
    assert "A-LIVE" in redo_slots  # 已完成的 v1 试听被找出并要求重做
    # 结束播出：事实快照仍引用开播绑定的 v1，完整播放 → 合格（不被中途换稿改写）
    r = client.post(f"/api/ads/playback/{pid_live}/stop", headers=h("dir1-token"), json={})
    assert r.status_code == 200, r.text
    assert r.json()["result"] == "complete"
    st = ads(client)
    live_p = next(p for p in st["playbacks"] if p["id"] == pid_live)
    assert live_p["played_material_id"] == "M-SPORT-V1"
    assert live_p["bound_material_id"] == "M-SPORT-V1"
    assert ct_account(st, "CT-08")["qualified_count"] == 1
    # 试听工单变为 redo，再推进 1 单位完成对 v2 的重做
    live_aud = next(a for a in st["auditions"] if a["slot_id"] == "A-LIVE")
    assert live_aud["status"] == "redo" and live_aud["material_id"] == m2
    rr = client.post(f"/api/ads/auditions/{live_aud['id']}/advance",
                     headers=h("host-token"), json={"units": 1})  # 主持也可试听
    assert rr.status_code == 200 and rr.json()["completed"] is True
    st = ads(client)
    assert next(a for a in st["auditions"] if a["slot_id"] == "A-LIVE")["status"] == "done"


def test_late_material_change_redo_for_coffee_two_slots(client):
    """CT-09 两条在 11:20 已完成旧稿试听；11:30 新稿获批 → 两条都被找出重做。"""
    st = ads(client)
    for sid in ("A-COF-1", "A-COF-2"):
        a = next(a for a in st["auditions"] if a["slot_id"] == sid)
        assert a["status"] == "done" and a["material_id"] == "M-COF-V1"
    set_clock(client, 11 * 3600 + 30 * 60)
    r = client.post("/api/ads/materials/M-COF-V2/client-approve",
                   headers=h("sales-token"), json={"signer": "晨光咖啡 晨露"})
    assert r.status_code == 200, r.text
    redos = {x["slot_id"] for x in r.json()["redo_auditions"]}
    assert redos == {"A-COF-1", "A-COF-2"}
    st = ads(client)
    for sid in ("A-COF-1", "A-COF-2"):
        a = next(a for a in st["auditions"] if a["slot_id"] == sid)
        assert a["status"] == "redo" and a["redo_count"] == 1 and a["done_units"] == 0
        resolve_slot(client, st, sid)
        st = ads(client)
        advance_slot(client, st, sid)
    st = ads(client)
    assert all(next(a for a in st["auditions"] if a["slot_id"] == sid)["status"] == "done"
               and next(a for a in st["auditions"] if a["slot_id"] == sid)["material_id"] == "M-COF-V2"
               for sid in ("A-COF-1", "A-COF-2"))


def test_role_permissions(client):
    # 销售不能审看素材
    r = client.post("/api/ads/materials/M-MILK-NEW/review", headers=h("sales-token"),
                    json={"approved": True})
    assert r.status_code == 403
    # 审看员不能核单裁定
    st = ads(client)
    pid = st["verifications"][0]["id"]
    r = client.post(f"/api/ads/verifications/{pid}/decide", headers=h("review-token"),
                    json={"decision": "rejected"})
    assert r.status_code == 403
    # 记者角色不属于广告操作角色（只读 state 可以）
    assert client.get("/api/ads/state", headers=h("rep1-token")).status_code == 200
    r = client.post("/api/ads/clock/set", headers=h("rep1-token"), json={"sec": 40000})
    assert r.status_code == 403
    # 无令牌 401
    assert client.get("/api/ads/state").status_code == 401


def test_ads_reset_restores_10am_snapshot(client):
    set_clock(client, 12 * 3600)
    client.post("/api/ads/materials/M-MILK-NEW/client-approve", headers=h("review-token"),
                json={})
    r = client.post("/api/ads/reset", headers=h("prod-token"))
    assert r.status_code == 200
    st = ads(client)
    assert st["clock_sec"] == 36000
    assert next(m for m in st["materials"] if m["id"] == "M-MILK-NEW")["client_status"] == "none"
    assert ct_account(st, "CT-02")["earned_yuan"] == 80
