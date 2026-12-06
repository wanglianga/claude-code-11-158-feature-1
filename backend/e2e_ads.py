"""广告承诺与播出核单 · 真实 HTTP 端到端演示脚本。

每个场景启动独立 uvicorn 进程 + 全新 SQLite，互不污染：

    .venv/bin/python e2e_ads.py

场景 A：12 条次日广告叙事 —— 10:00 排单 / 11:00 换稿停旧 / 11:55 临播解析 /
        12 个试听工作单位；对照制单绑定 24 单位；模拟 WAV 时长不缩短。
场景 B：120 元 3 次（40 元/次）金额核对 —— 两次合格一次中断 = 80/40；
        核单驳回 → 客户同意补播 → 补播再中断仍 80 → 第二次补播完整 → 120；原事实保留。
场景 C：五个异常检查点 —— 邻接复检/移走中间广告、同合同两人占最后一次、
        同素材改名哈希不变、节目超时撤广告、放错素材/窗口不符/90% 规则确认/播放中换稿重做。
"""

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import wave

PASS, FAIL = 0, 0
PY = sys.executable
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {label}")
    else:
        FAIL += 1
        print(f"  ✗ {label} {extra}")


class Server:
    def __init__(self, port):
        self.port = port
        self.tmp = tempfile.mkdtemp(prefix="ads-e2e-")
        self.db = os.path.join(self.tmp, "ads-e2e.db")
        self.proc = None

    def start(self):
        env = dict(os.environ, NEWSROOM_DB=self.db)
        self.proc = subprocess.Popen(
            [PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=BACKEND_DIR, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(150):
            try:
                self.call("GET", "/api/users")
                return self
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("ads server did not start")

    def stop(self):
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def call(self, method, path, token=None, body=None, raw=False):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Token"] = token
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}" + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                content = r.read()
                if raw:
                    return r.status, content
                return r.status, json.loads(content.decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            content = e.read().decode("utf-8") or "{}"
            if raw:
                return e.code, content.encode()
            try:
                return e.code, json.loads(content)
            except ValueError:
                return e.code, {"detail": content}

    def ads(self, token="prod-token"):
        return self.call("GET", "/api/ads/state", token)[1]

    def aud_id(self, st, slot_id):
        return next(a["id"] for a in st["auditions"] if a["slot_id"] == slot_id)

    def resolve_one(self, slot_id, token="dir1-token"):
        return self.call("POST", "/api/ads/auditions/resolve", token, {"slot_ids": [slot_id]})

    def advance_one(self, slot_id, token="dir1-token"):
        st = self.ads(token)
        aid = self.aud_id(st, slot_id)
        return self.call("POST", f"/api/ads/auditions/{aid}/advance", token, {"units": 1})

    def wav_duration(self, material_id, token="dir1-token"):
        code, content = self.call("GET", f"/api/ads/audio/{material_id}/tone.wav?token={token}", raw=True)
        if code != 200:
            return None, code
        with wave.open(io.BytesIO(content), "rb") as w:
            return w.getnframes() / w.getframerate(), code


# ---------------------------------------------------------------- scenario A
def scenario_narrative():
    print("\n== 场景 A：12 条次日广告 · 10:00 排单 · 11:00 换稿 · 11:55 试听 12 单位")
    s = Server(8121).start()
    try:
        st = s.ads("dir1-token")
        check("广告演示时钟种子为 10:00", st["clock_sec"] == 36000 and st["clock_text"] == "10:00:00", st["clock_text"])
        main = [x for x in st["slots"] if x["contract_id"] == "CT-01"]
        check("星辰客户 12 条广告", len(main) == 12, len(main))
        check("12 条分处 12 个不相邻广告块", len({x["block_id"] for x in main}) == 12)
        wa = st["work_accounting"]
        check("临播绑定初始尚需 12 试听单位", wa["deferred"]["remaining_units"] == 12
              and wa["deferred"]["done_units"] == 0)
        check("制单绑定对照测算为 24（12 作废+12 重做）",
              wa["lock_reference"]["total_work_units"] == 24
              and wa["lock_reference"]["wasted_units"] == 12
              and wa["lock_reference"]["redo_units_required"] == 12)
        old = next(m for m in st["materials"] if m["id"] == "M-MILK-OLD")
        new = next(m for m in st["materials"] if m["id"] == "M-MILK-NEW")
        check("10:00 旧素材审看签名+客户签认+启用",
              old["review_status"] == "approved" and old["client_status"] == "signed" and old["lifecycle"] == "active")
        check("新稿自带审看签名但 10:00 未客户签认",
              new["review_status"] == "approved" and bool(new["review_signature"])
              and new["client_status"] == "none" and new["lifecycle"] == "candidate")
        code, body = s.call("POST", "/api/ads/playback/start", "dir1-token", {"slot_id": "A01"})
        check("未试听不能开播（门禁）", code == 409 and "试听" in body.get("detail", ""), (code, body))
        # 新角色令牌可用，主 /api/state 内嵌 ads
        code, st_main = s.call("GET", "/api/state", "verify-token")
        check("核单员令牌访问主状态且含 ads", code == 200 and "ads" in st_main and st_main["ads"]["day_date"] == "2026-12-07")
        code, users = s.call("GET", "/api/users")
        check("登录页含 10 个演示身份（含销售/审看/核单）", len(users["users"]) == 10, len(users["users"]))

        s.call("POST", "/api/ads/clock/set", "review-token", {"sec": 39600})
        code, body = s.call("POST", "/api/ads/materials/M-MILK-NEW/client-approve", "review-token",
                            {"signer": "星辰乳业 周敏"})
        check("11:00 客户批准新稿并停旧", code == 200, body)
        check("停旧对象为 M-MILK-OLD", body.get("stopped_material_ids") == ["M-MILK-OLD"], body)
        check("12 条尚未试听 → 换稿零重做（临播绑定优势）", body.get("redo_auditions") == [])
        st = s.ads()
        check("新稿成为当前有效素材",
              next(m for m in st["materials"] if m["id"] == "M-MILK-NEW")["lifecycle"] == "active")
        check("A01 解析目标已是新稿", next(x for x in st["slots"] if x["id"] == "A01")["resolved_material"]["id"] == "M-MILK-NEW")

        s.call("POST", "/api/ads/clock/set", "dir1-token", {"sec": 41700})
        code, body = s.call("POST", "/api/ads/auditions/resolve", "dir1-token", {})
        check("11:55 临播解析成功", code == 200, body)
        main_ids = {f"A{i:02d}" for i in range(1, 13)}
        check("解析覆盖 12 条主广告最终素材",
              len([x for x in body["resolved"] if x["slot_id"] in main_ids]) == 12, body.get("resolved"))
        for i in range(1, 13):
            sid = f"A{i:02d}"
            code, body = s.advance_one(sid)
            check(f"{sid} 推进 1 个试听单位并完成", code == 200 and body.get("completed") is True, (code, body))
        st = s.ads()
        dd = st["work_accounting"]["deferred"]
        check("12 条最终试听全部完成（12/12，尚需 0）", dd["done_units"] == 12 and dd["remaining_units"] == 0
              and dd["completed_slots"] == 12, dd)
        check("采用路线总工作量=12（非 24）", dd["total_work_units"] == 12)
        dur, code = s.wav_duration("M-MILK-NEW")
        check("新稿模拟音源真实时长=合同固定 30s（未缩短掩盖）", code == 200 and dur is not None and abs(dur - 30) < 0.05, (dur, code))
        code, _ = s.call("GET", "/api/ads/audio/M-MILK-NEW/tone.wav")
        check("广告音源需令牌（无令牌 401）", code == 401, code)
        # 主持也可推进试听（角色兼容）——对一条其他工单验证权限边界已在 C 场景覆盖
    finally:
        s.stop()


# ---------------------------------------------------------------- scenario B
def scenario_money_makeup():
    print("\n== 场景 B：120 元 3 次 = 40/次 · 80/40 · 补播继承权益 · 再中断不累计")
    s = Server(8122).start()
    try:
        st = s.ads("verify-token")
        c2 = next(c for c in st["contracts"] if c["id"] == "CT-02")
        a = c2["accounting"]
        check("CT-02 合同 120 元 / 3 次 / 单价 40",
              c2["total_amount_yuan"] == 120 and a["purchased_count"] == 3 and a["unit_value_yuan"] == 40)
        check("种子：两次合格 + 一次中断待核 → 已履约 80 / 缺口 40",
              a["qualified_count"] == 2 and a["pending_verify_count"] == 1
              and a["earned_yuan"] == 80 and a["gap_value_yuan"] == 40, a)
        pid = next(p["id"] for p in st["verifications"] if p["slot_id"] == "A-HX-3")
        code, body = s.call("POST", f"/api/ads/verifications/{pid}/decide", "verify-token",
                           {"decision": "confirmed"})
        check("严格合同下核单员不能确认 15/30 半播", code == 409 and "完整性规则" in body.get("detail", ""), (code, body))
        code, body = s.call("POST", f"/api/ads/verifications/{pid}/decide", "verify-token",
                           {"decision": "rejected", "note": "半播中断，不合格"})
        check("核单驳回成功", code == 200, body)
        st = s.ads()
        a = next(c for c in st["contracts"] if c["id"] == "CT-02")["accounting"]
        check("驳回后仍为 80/40 且生成补播待办", a["earned_yuan"] == 80 and a["gap_value_yuan"] == 40
              and any("CT-02" in t["text"] and "补播" in t["text"] for t in st["todos"]))

        code, _ = s.call("POST", "/api/ads/makeups", "sales-token", {
            "contract_id": "CT-02", "entitlement_id": "CT-02-E3", "block_id": "B50",
            "reason": "协商补播", "client_agreed": False})
        check("无客户同意不能排补播", code == 409)
        code, body = s.call("POST", "/api/ads/makeups", "sales-token", {
            "contract_id": "CT-02", "entitlement_id": "CT-02-E3", "block_id": "B50",
            "reason": "客户同意午间补播第 3 次", "client_agreed": True, "client_note": "李铎邮件"})
        check("客户同意 → 补播排入 B50 新时段", code == 200, body)
        mk1, slot1 = body["makeup_id"], body["slot_id"]
        st = s.ads()
        check("补播段继承同一权益 CT-02-E3",
              next(x for x in st["slots"] if x["id"] == slot1)["entitlement_id"] == "CT-02-E3"
              and next(m for m in st["makeups"] if m["id"] == mk1)["status"] == "scheduled")
        s.resolve_one(slot1)
        code, body = s.advance_one(slot1)
        check("补播段完成 1 个试听单位", code == 200 and body.get("completed"), (code, body))
        s.call("POST", "/api/ads/clock/set", "dir1-token", {"sec": 45600})
        code, body = s.call("POST", "/api/ads/playback/start", "dir1-token", {"slot_id": slot1})
        check("补播第一次开播", code == 200, body)
        mp1 = body["playback_id"]
        code, body = s.call("POST", f"/api/ads/playback/{mp1}/stop", "dir1-token",
                            {"played_sec": 15, "note": "补播再次中断"})
        check("补播再次中断 → interrupted 待核", code == 200 and body["result"] == "interrupted"
              and body["verify_status"] == "pending", body)
        st = s.ads()
        mp1p = next(p for p in st["verifications"] if p["id"] == mp1)
        s.call("POST", f"/api/ads/verifications/{mp1p['id']}/decide", "verify-token", {"decision": "rejected"})
        a = next(c for c in s.ads()["contracts"] if c["id"] == "CT-02")["accounting"]
        check("补播再中断仍不能累计成功（仍 2 次/80 元）", a["qualified_count"] == 2 and a["earned_yuan"] == 80, a)

        code, body = s.call("POST", "/api/ads/makeups", "sales-token", {
            "contract_id": "CT-02", "entitlement_id": "CT-02-E3", "block_id": "B51",
            "reason": "首次补播再中断，客户同意第二次补播", "client_agreed": True})
        check("第二次补播占 B51 另一新时段", code == 200, body)
        slot2 = body["slot_id"]
        s.resolve_one(slot2)
        s.advance_one(slot2)
        s.call("POST", "/api/ads/clock/set", "dir1-token", {"sec": 45900})
        code, body = s.call("POST", "/api/ads/playback/start", "dir1-token", {"slot_id": slot2})
        check("第二次补播开播", code == 200, body)
        mp2 = body["playback_id"]
        code, body = s.call("POST", f"/api/ads/playback/{mp2}/stop", "dir1-token", {})
        check("第二次补播完整播出 → 系统按规则自动合格", code == 200 and body["result"] == "complete"
              and body["verify_status"] == "auto_confirmed", body)
        a = next(c for c in s.ads()["contracts"] if c["id"] == "CT-02")["accounting"]
        check("合同履约 3/3、金额 120、缺口归零", a["qualified_count"] == 3 and a["earned_yuan"] == 120
              and a["gap_count"] == 0, a)
        st = s.ads()
        pids = {p["id"] for p in st["playbacks"]}
        check("原失败事实 #%s 与两次补播事实均保留" % pid, {pid, mp1, mp2} <= pids)
        orig = next(p for p in st["playbacks"] if p["id"] == pid)
        check("原中断事实结论保持 rejected 不被改写", orig["result"] == "interrupted"
              and orig["verify_status"] == "rejected")
    finally:
        s.stop()


# ---------------------------------------------------------------- scenario C
def scenario_anomalies():
    print("\n== 场景 C：邻接 / 占权益 / 改名 / 超时撤广告 / 错素材 / 窗口 / 换稿 ==")
    s = Server(8123).start()
    try:
        st = s.ads()
        b30 = next(b for b in st["blocks"] if b["id"] == "B30")
        check("B30 初始 汽车-饮料-汽车 无冲突", b30["violations"] == [])

        code, body = s.call("POST", "/api/ads/slots/move", "prod-token",
                            {"slot_id": "A-ADJ-2", "block_id": "B80"})
        check("移走中间饮料广告成功", code == 200, body)
        check("目标块 B80 无冲突", body["violations"]["new_block"] == [])
        b30 = next(b for b in s.ads()["blocks"] if b["id"] == "B30")
        check("B30 重新检查出两汽车相邻冲突", len(b30["violations"]) == 1
              and set(b30["violations"][0]["slot_ids"]) == {"A-ADJ-1", "A-ADJ-3"}
              and b30["violations"][0]["category"] == "汽车", b30["violations"])
        s.resolve_one("A-ADJ-1")
        s.advance_one("A-ADJ-1")
        code, body = s.call("POST", "/api/ads/playback/start", "dir1-token", {"slot_id": "A-ADJ-1"})
        check("邻接冲突未解除禁止开播", code == 409 and "相邻竞争类别冲突" in body.get("detail", ""), (code, body))

        code, body = s.call("POST", "/api/ads/blocks/B30/insert-program", "prod-token",
                            {"title": "路况播报（节目插入）", "position": 1})
        check("补入节目段成功", code == 200, body)
        check("补入节目把两汽车隔开 → 冲突解除（复检）", body["violations"] == [], body["violations"])
        code, body = s.call("POST", "/api/ads/slots/move", "prod-token",
                            {"slot_id": "A-ADJ-2", "block_id": "B30", "position": 1})
        check("中间广告移回后恢复合法邻接", code == 200 and body["violations"]["new_block"] == [], body)

        code, body = s.call("POST", "/api/ads/slots", "sales-token",
                            {"block_id": "B80", "contract_id": "CT-06", "entitlement_no": 3})
        check("sales-1 占用 CT-06 最后一次权益 E3", code == 200, body)
        code, body = s.call("POST", "/api/ads/slots", "sales2-token",
                            {"block_id": "B80", "contract_id": "CT-06", "entitlement_no": 3})
        check("同合同两人占最后一次 → 第二次 409", code == 409 and "已被广告段" in body.get("detail", ""), (code, body))
        st = s.ads()
        occupied = [x for x in st["slots"] if x["entitlement_id"] == "CT-06-E3"
                    and x["status"] in ("proposed", "placed", "playing")]
        check("E3 只有一个在排广告段", len(occupied) == 1, len(occupied))
        code, _ = s.call("POST", "/api/ads/slots/reorder", "sales-token",
                         {"block_id": "B30", "ordered_slot_ids": ["A-ADJ-1"]})
        check("销售无权调序（403）", code == 403, code)

        st = s.ads()
        drink = next(m for m in st["materials"] if m["id"] == "M-DRINK")
        old_hash, old_name = drink["content_hash"], drink["file_name"]
        dur_before, code = s.wav_duration("M-DRINK")
        check("绿洲素材音源为合同 20s", code == 200 and abs(dur_before - 20) < 0.05, (dur_before, code))
        code, body = s.call("POST", "/api/ads/materials/M-DRINK/rename", "sales-token",
                            {"file_name": "绿洲气泡水_20s_客户改文件名.wav"})
        check("同素材改文件名成功且哈希不变", code == 200 and body["content_hash"] == old_hash, body)
        st = s.ads()
        drink2 = next(m for m in st["materials"] if m["id"] == "M-DRINK")
        check("状态中文件名已更新、内容哈希仍一致",
              drink2["file_name"] != old_name and drink2["content_hash"] == old_hash)

        code, body = s.call("POST", "/api/ads/blocks/B40/overrun-withdraw", "prod-token",
                            {"reason": "主节目超时，12:10 广告块被吞"})
        check("节目超时撤广告成功", code == 200 and [w["slot_id"] for w in body["withdrawn"]] == ["A-OVR"], body)
        check("撤广告同时生成补播协商单", len(body.get("makeup_ids", [])) == 1, body)
        st = s.ads()
        ovr = next(x for x in st["slots"] if x["id"] == "A-OVR")
        check("A-OVR 状态 removed 且保留错过原因", ovr["status"] == "removed" and "超时" in (ovr["removal_reason"] or ""))
        mk = next(m for m in st["makeups"] if m["id"] in body["makeup_ids"])
        check("超时缺口补播单为 requested / 未同意", mk["status"] == "requested" and mk["client_agreed"] == 0)
        check("交班/广告待办含超时补播协商", any("A-OVR" in t["text"] and "补播协商" in t["text"] for t in st["todos"]))

        # 放错素材
        s.resolve_one("A-WRONG")
        s.advance_one("A-WRONG")
        s.call("POST", "/api/ads/clock/set", "dir1-token", {"sec": 21 * 3600})
        code, body = s.call("POST", "/api/ads/playback/start", "dir1-token",
                            {"slot_id": "A-WRONG", "material_id": "M-HX-1"})
        check("A-WRONG 故意喂恒信素材开播", code == 200, body)
        pid_wrong = body["playback_id"]
        code, body = s.call("POST", f"/api/ads/playback/{pid_wrong}/stop", "dir1-token", {})
        check("放错素材判定 wrong_material 且规则不可确认",
              code == 200 and body["result"] == "wrong_material" and body["rule_eligible"] is False, body)
        code, body = s.call("POST", f"/api/ads/verifications/{pid_wrong}/decide", "verify-token",
                            {"decision": "confirmed"})
        check("错素材核单确认被规则拒绝（409）", code == 409, (code, body))
        s.call("POST", f"/api/ads/verifications/{pid_wrong}/decide", "verify-token", {"decision": "rejected"})
        a6 = next(c for c in s.ads()["contracts"] if c["id"] == "CT-06")["accounting"]
        check("错素材不计入 CT-06 合格次数", a6["qualified_count"] == 0, a6)

        # 窗口不符
        s.resolve_one("A-WIN")
        s.advance_one("A-WIN")
        s.call("POST", "/api/ads/clock/set", "dir1-token", {"sec": 15 * 3600})
        code, body = s.call("POST", "/api/ads/playback/start", "dir1-token", {"slot_id": "A-WIN"})
        check("A-WIN 在 15:00（窗口 08–10 外）开播", code == 200, body)
        pid_win = body["playback_id"]
        code, body = s.call("POST", f"/api/ads/playback/{pid_win}/stop", "dir1-token", {})
        check("窗口不符判定 window_mismatch", code == 200 and body["result"] == "window_mismatch"
              and body["rule_eligible"] is False, body)
        s.call("POST", f"/api/ads/verifications/{pid_win}/decide", "verify-token", {"decision": "rejected"})

        # 90% 完整性规则可确认
        s.resolve_one("A-NEAR")
        s.advance_one("A-NEAR")
        s.call("POST", "/api/ads/clock/set", "dir1-token", {"sec": 19 * 3600 + 10 * 60})
        code, body = s.call("POST", "/api/ads/playback/start", "dir1-token", {"slot_id": "A-NEAR"})
        check("A-NEAR 19:10 开播", code == 200, body)
        pid_near = body["playback_id"]
        code, body = s.call("POST", f"/api/ads/playback/{pid_near}/stop", "dir1-token",
                             {"played_sec": 27})
        check("27/30 中断但满足合同 90% 规则 → rule_eligible",
              code == 200 and body["result"] == "interrupted" and body["rule_eligible"] is True, body)
        code, body = s.call("POST", f"/api/ads/verifications/{pid_near}/decide", "verify-token",
                           {"decision": "confirmed", "note": "达到 90% 完整性规则"})
        check("核单员按规则确认 90% 完整播放合格", code == 200, body)
        a3 = next(c for c in s.ads()["contracts"] if c["id"] == "CT-03")["accounting"]
        check("CT-03 第 2 次合格（30 元），超时撤下的第 1 次仍缺口", a3["qualified_count"] == 1
              and a3["earned_yuan"] == 30 and a3["gap_count"] == 1, a3)

        # 播放中客户换稿
        s.resolve_one("A-LIVE")
        s.advance_one("A-LIVE")
        s.call("POST", "/api/ads/clock/set", "dir1-token", {"sec": 20 * 3600})
        code, body = s.call("POST", "/api/ads/playback/start", "dir1-token", {"slot_id": "A-LIVE"})
        check("A-LIVE 用 v1 开播", code == 200, body)
        pid_live = body["playback_id"]
        code, body = s.call("POST", "/api/ads/materials/register", "review-token", {
            "contract_id": "CT-08", "version_label": "v2 播放中换稿",
            "file_name": "悦动运动饮料_30s_v2_换稿.wav", "freq": 659.25})
        check("播放中登记新素材", code == 200, body)
        m2 = body["material_id"]
        code, _ = s.call("POST", f"/api/ads/materials/{m2}/review", "review-token",
                         {"approved": True, "note": "播放中到达，审看签名"})
        check("新素材审看签名", code == 200)
        code, body = s.call("POST", f"/api/ads/materials/{m2}/client-approve", "review-token",
                            {"signer": "悦动饮料 姚动"})
        check("播放中客户批准 v2 并停旧", code == 200, body)
        check("系统找出 A-LIVE 已完成的 v1 试听并要求重做",
              "A-LIVE" in {x["slot_id"] for x in body.get("redo_auditions", [])}, body)
        code, body = s.call("POST", f"/api/ads/playback/{pid_live}/stop", "dir1-token", {})
        check("在播事实按快照引用 v1 完整播放 → 合格（中途换稿不改写事实）",
              code == 200 and body["result"] == "complete" and body["verify_status"] == "auto_confirmed", body)
        st = s.ads()
        lp = next(p for p in st["playbacks"] if p["id"] == pid_live)
        check("播放事实快照素材为 M-SPORT-V1", lp["played_material_id"] == "M-SPORT-V1"
              and lp["bound_material_id"] == "M-SPORT-V1")
        check("CT-08 计 1 次合格", next(c for c in st["contracts"] if c["id"] == "CT-08")["accounting"]["qualified_count"] == 1)
        la = next(a for a in st["auditions"] if a["slot_id"] == "A-LIVE")
        check("A-LIVE 试听工单转为 redo 并绑定 v2", la["status"] == "redo" and la["material_id"] == m2)
        code, body = s.call("POST", f"/api/ads/auditions/{la['id']}/advance", "host-token", {"units": 1})
        check("主持人对重做试听推进 1 单位完成", code == 200 and body.get("completed"), (code, body))

        # CT-09 两条旧稿试听在 11:20 已完成，11:30 新稿获批 → 两条都重做
        s.call("POST", "/api/ads/clock/set", "sales-token", {"sec": 11 * 3600 + 30 * 60})
        code, body = s.call("POST", "/api/ads/materials/M-COF-V2/client-approve", "sales-token",
                            {"signer": "晨光咖啡 晨露"})
        check("CT-09 新稿获批", code == 200, body)
        check("两条已完成试听 A-COF-1/2 均被找出重做",
              {x["slot_id"] for x in body.get("redo_auditions", [])} == {"A-COF-1", "A-COF-2"}, body)

        # 权限
        code, _ = s.call("POST", "/api/ads/materials/M-MILK-NEW/review", "sales-token", {"approved": True})
        check("销售不能审看素材（403）", code == 403)
        code, _ = s.call("POST", "/api/ads/verifications/1/decide", "review-token", {"decision": "rejected"})
        check("审看员不能核单裁定（403）", code == 403)
        code, _ = s.call("POST", "/api/ads/clock/set", "rep1-token", {"sec": 40000})
        check("记者不能改广告时钟（403）", code == 403)
        code, _ = s.call("GET", "/api/ads/state")
        check("无令牌访问广告状态 401", code == 401)

        # 重置
        code, _ = s.call("POST", "/api/ads/reset", "prod-token", {})
        check("重置演示数据成功", code == 200)
        st = s.ads()
        check("重置后时钟回到 10:00、新稿未签认、CT-02 回到 80/40",
              st["clock_sec"] == 36000
              and next(m for m in st["materials"] if m["id"] == "M-MILK-NEW")["client_status"] == "none"
              and next(c for c in st["contracts"] if c["id"] == "CT-02")["accounting"]["earned_yuan"] == 80)
    finally:
        s.stop()


def main():
    scenario_narrative()
    scenario_money_makeup()
    scenario_anomalies()
    print(f"\n广告 e2e 结果：{PASS} 通过 / {FAIL} 失败")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
