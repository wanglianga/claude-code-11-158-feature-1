"""广告承诺与播出核单域（广告履约台）。

设计要点（本题选定 **临播绑定协议 / deferred binding**）：

* 制单（10:00）只绑定「合同权益 + 允许的候选素材集合」，广告段对应合同的一次具体
  履约（entitlement），此时不锁定具体素材、不产生最终试听工作量。
* 11:00 客户批准新素材并停旧（新旧两份都带审看签名）。
* 11:55 临播准备时才解析「当前有效素材」（审看通过 + 客户签认 + 启用中），
  每条广告的最终素材试听需要 1 个可推进工作单位，12 条共 12 单位。
* 对照测算（纯规则，不建第二套播单）：若采用制单绑定，10:00 已试听旧素材 12 单位，
  换稿后必须重做 12 单位，合计 24 单位、其中 12 单位作废。
* 真正开播写 ``ad_playbacks`` 事实：引用合同、开播时绑定素材快照、实际喂播素材
  （按内容哈希判定，改名不影响）、实际起止与完整播放结果。半播 / 窗口不符 /
  错素材只生成待核，核单员按合同完整性规则裁定；合格次数永远由事实与裁定推导，
  不把计划条数相加。
* 金额只做权益核对：单价 = 合同额 / 购买次数（120 元 / 3 次 = 40 元/次）。
* 补播另占新时段但继承同一 entitlement；原失败事实保留；补播再失败仍不累计成功。

本模块复用主任务的 SQLite 连接、用户令牌、事件/待办表与本地模拟 WAV 音源。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .audio import tone_wav
from .db import connect, log_event, write_tx
from .models import current_user, require
from .recovery import fmt as fmt_hms

AD_DAY = "2026-12-07"  # 主任务节目日 2026-12-06 的次日
PROTOCOL = "deferred"  # 临播绑定（本题选定的唯一在线协议）

T_ORDER = 10 * 3600          # 10:00 排单完成
T_CHANGE = 11 * 3600         # 11:00 客户批准新稿并停旧
T_AUDITION_START = 11 * 3600 + 55 * 60  # 11:55 开始最终试听
T_CLOCK_SEED = T_ORDER

RESULT_LABEL = {
    "playing": "播出中",
    "complete": "完整播放",
    "interrupted": "播放中断",
    "wrong_material": "放错素材",
    "window_mismatch": "窗口不符",
}

VERIFY_LABEL = {
    "none": "未结束",
    "pending": "待核",
    "auto_confirmed": "系统按合同规则确认",
    "confirmed": "核单员确认合格",
    "rejected": "核单员判定不合格",
}

# ---------------------------------------------------------------- schema

ADS_SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS ad_meta (
  id INTEGER PRIMARY KEY CHECK (id=1),
  day_date TEXT NOT NULL,
  protocol TEXT NOT NULL DEFAULT 'deferred',
  clock_sec REAL NOT NULL DEFAULT 36000
);

CREATE TABLE IF NOT EXISTS ad_contracts (
  id TEXT PRIMARY KEY,
  campaign TEXT NOT NULL,
  client_name TEXT NOT NULL,
  brand TEXT NOT NULL,
  category TEXT NOT NULL,
  valid_date TEXT NOT NULL,
  windows_json TEXT NOT NULL,
  purchased_count INTEGER NOT NULL,
  fixed_duration_sec INTEGER NOT NULL,
  unit_value_yuan INTEGER NOT NULL,
  total_amount_yuan INTEGER NOT NULL,
  completeness_json TEXT NOT NULL,
  sales_owner_id TEXT,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','closed')),
  created_at_sec REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS ad_entitlements (
  id TEXT PRIMARY KEY,
  contract_id TEXT NOT NULL REFERENCES ad_contracts(id),
  no INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','verifying','qualified','failed')),
  UNIQUE(contract_id, no)
);

CREATE TABLE IF NOT EXISTS ad_materials (
  id TEXT PRIMARY KEY,
  contract_id TEXT NOT NULL REFERENCES ad_contracts(id),
  version_label TEXT NOT NULL,
  file_name TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  duration_sec INTEGER NOT NULL,
  freq REAL NOT NULL,
  review_status TEXT NOT NULL DEFAULT 'pending'
    CHECK (review_status IN ('pending','approved','rejected')),
  reviewer_id TEXT,
  review_signature TEXT,
  reviewed_at_sec REAL,
  review_note TEXT,
  client_status TEXT NOT NULL DEFAULT 'none' CHECK (client_status IN ('none','signed')),
  client_signer TEXT,
  client_signature TEXT,
  client_signed_at_sec REAL,
  lifecycle TEXT NOT NULL DEFAULT 'candidate'
    CHECK (lifecycle IN ('candidate','active','stopped')),
  note TEXT,
  created_at_sec REAL NOT NULL,
  UNIQUE(contract_id, version_label)
);

CREATE TABLE IF NOT EXISTS ad_blocks (
  id TEXT PRIMARY KEY,
  label TEXT NOT NULL,
  scheduled_sec INTEGER NOT NULL,
  context TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','finalized'))
);

CREATE TABLE IF NOT EXISTS ad_slots (
  id TEXT PRIMARY KEY,
  block_id TEXT NOT NULL REFERENCES ad_blocks(id),
  position INTEGER NOT NULL,
  kind TEXT NOT NULL DEFAULT 'ad' CHECK (kind IN ('ad','program')),
  title TEXT NOT NULL,
  contract_id TEXT REFERENCES ad_contracts(id),
  entitlement_id TEXT REFERENCES ad_entitlements(id),
  fulfillment_no INTEGER,
  status TEXT NOT NULL DEFAULT 'placed'
    CHECK (status IN ('proposed','placed','playing','played','removed')),
  proposed_by TEXT,
  proposed_at_sec REAL,
  removal_reason TEXT,
  makeup_id TEXT,
  created_at_sec REAL NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS one_active_entitlement_slot
  ON ad_slots(entitlement_id)
  WHERE kind='ad' AND status IN ('proposed','placed','playing');

CREATE TABLE IF NOT EXISTS ad_auditions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  slot_id TEXT NOT NULL UNIQUE REFERENCES ad_slots(id),
  material_id TEXT REFERENCES ad_materials(id),
  required_units INTEGER NOT NULL DEFAULT 1,
  done_units INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'waiting'
    CHECK (status IN ('waiting','open','auditing','done','redo')),
  redo_count INTEGER NOT NULL DEFAULT 0,
  attempts_json TEXT NOT NULL DEFAULT '[]',
  auditor_id TEXT,
  started_at_sec REAL,
  completed_at_sec REAL,
  updated_at_sec REAL
);

CREATE TABLE IF NOT EXISTS ad_playbacks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  slot_id TEXT NOT NULL REFERENCES ad_slots(id),
  contract_id TEXT NOT NULL,
  entitlement_id TEXT,
  block_id TEXT NOT NULL,
  bound_material_id TEXT NOT NULL,
  played_material_id TEXT NOT NULL,
  played_material_hash TEXT NOT NULL,
  played_file_name TEXT NOT NULL,
  planned_duration_sec INTEGER NOT NULL,
  actual_start_sec REAL NOT NULL,
  actual_end_sec REAL NOT NULL,
  played_sec REAL NOT NULL,
  window_start_sec REAL,
  window_end_sec REAL,
  in_window INTEGER NOT NULL DEFAULT 0,
  ratio REAL NOT NULL,
  material_match INTEGER NOT NULL DEFAULT 0,
  result TEXT NOT NULL CHECK (result IN ('playing','complete','interrupted','wrong_material','window_mismatch')),
  verify_status TEXT NOT NULL DEFAULT 'none'
    CHECK (verify_status IN ('none','pending','auto_confirmed','confirmed','rejected')),
  rule_eligible INTEGER NOT NULL DEFAULT 0,
  started_by TEXT,
  stopped_by TEXT,
  verify_by TEXT,
  verified_at_sec REAL,
  verify_note TEXT,
  note TEXT,
  created_at_sec REAL NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS one_ad_playing
  ON ad_playbacks(result) WHERE result='playing';

CREATE TABLE IF NOT EXISTS ad_makeups (
  id TEXT PRIMARY KEY,
  contract_id TEXT NOT NULL REFERENCES ad_contracts(id),
  entitlement_id TEXT REFERENCES ad_entitlements(id),
  origin_slot_id TEXT,
  origin_playback_id INTEGER,
  reason TEXT NOT NULL,
  client_agreed INTEGER NOT NULL DEFAULT 0,
  client_note TEXT,
  requested_by TEXT,
  requested_at_sec REAL,
  status TEXT NOT NULL DEFAULT 'requested'
    CHECK (status IN ('requested','scheduled','completed','cancelled')),
  block_id TEXT,
  slot_id TEXT,
  scheduled_at_sec REAL
);
"""

_WAV_CACHE: dict[str, bytes] = {}


def material_wav(material: dict) -> bytes:
    """Honest-duration local simulation WAV for a material (cached by id)."""
    mid = material["id"]
    if mid not in _WAV_CACHE:
        _WAV_CACHE[mid] = tone_wav(
            duration_sec=float(material["duration_sec"]), freq=float(material["freq"])
        )
    return _WAV_CACHE[mid]


def hash_wav(duration_sec: int, freq: float) -> str:
    return hashlib.sha256(tone_wav(duration_sec, freq)).hexdigest()


# ---------------------------------------------------------------- seed data

def _w(h: int, m: int = 0, s: int = 0) -> int:
    return h * 3600 + m * 60 + s


# (id, campaign, client, brand, category, windows[(h,m,h,m)], purchased, dur, unit,
#  min_ratio, require_window, sales_owner)
CONTRACTS_SEED = [
    ("CT-01", "次日全天品牌陪伴计划", "星辰乳业有限公司", "星辰鲜乳", "乳制品",
     [(_w(7), _w(9, 30)), (_w(11, 30), _w(13, 30)), (_w(14), _w(16)),
      (_w(17), _w(19, 30)), (_w(20, 30), _w(22))],
     12, 30, 50, 1.0, True, "sales-1"),
    ("CT-02", "周末购车季·三次承诺", "恒信汽车销售集团", "恒信汽车", "汽车",
     [(_w(7), _w(9)), (_w(12), _w(13)), (_w(18), _w(20))],
     3, 30, 40, 1.0, True, "sales-1"),
    ("CT-03", "社区健康日", "康泰大药房连锁", "康泰药房", "医药健康",
     [(_w(12), _w(14)), (_w(19), _w(21))],
     2, 30, 30, 0.9, True, "sales-1"),
    ("CT-04", "都市通勤轿享", "驰越汽车销售公司", "驰越汽车", "汽车",
     [(_w(12), _w(22))], 1, 30, 50, 1.0, True, "sales-2"),
    ("CT-05", "清爽一夏饮品", "绿洲饮品有限公司", "绿洲气泡水", "饮料",
     [(_w(12), _w(22))], 1, 20, 20, 1.0, True, "sales-2"),
    ("CT-06", "新居焕新季", "华灯家居集团", "华灯家居", "家居建材",
     [(_w(10), _w(22))], 3, 30, 60, 1.0, True, "sales-1"),
    ("CT-07", "跨界出行推广", "远航汽车有限公司", "远航汽车", "汽车",
     [(_w(12), _w(22))], 1, 30, 50, 1.0, True, "sales-2"),
    ("CT-08", "运动补给计划", "悦动饮料股份公司", "悦动运动饮料", "饮料",
     [(_w(12), _w(22))], 1, 30, 25, 1.0, True, "sales-1"),
    ("CT-09", "晨光咖啡早餐档", "晨光咖啡连锁", "晨光咖啡", "餐饮",
     [(_w(12), _w(14)), (_w(18), _w(21))], 2, 15, 15, 1.0, True, "sales-2"),
    ("CT-10", "社区便民服务", "环城物业服务公司", "环城物业", "生活服务",
     [(_w(8), _w(10))], 1, 20, 30, 1.0, True, "sales-1"),
]

# 12 个互不相邻广告块的开播名义时刻（全部落在 CT-01 可播窗口内）
MAIN_BLOCK_TIMES = [
    _w(12, 5), _w(13, 5), _w(14, 15), _w(15, 20),
    _w(17, 10), _w(17, 55), _w(18, 30), _w(19, 10),
    _w(20, 35), _w(20, 55), _w(21, 15), _w(21, 35),
]

# (block_id, label, scheduled, context)
BLOCKS_SEED = [
    *[(f"B{i:02d}", f"广告块 {i:02d}", MAIN_BLOCK_TIMES[i - 1],
       "节目板块之间的独立广告块，与其余 11 块互不相邻") for i in range(1, 13)],
    ("B20", "广告块 B20 · 早间出行", _w(7, 30), "早间新闻板块后（CT-02 第 1 次履约）"),
    ("B21", "广告块 B21 · 早间服务", _w(8, 5), "早间服务资讯后（CT-02 第 2 次履约）"),
    ("B22", "广告块 B22 · 早间收束", _w(8, 47), "早间档收束前（CT-02 第 3 次履约中断）"),
    ("B30", "广告块 B30 · 傍晚连播", _w(18, 20), "三条广告连排：汽车 / 饮料 / 汽车，中间饮料隔开竞争类别"),
    ("B40", "广告块 B40 · 午间", _w(12, 10), "主节目超时风险块（CT-03 第 1 次履约，演示超时撤广告）"),
    ("B50", "广告块 B50 · 补播协商时段", _w(12, 40), "为 CT-02 缺口协商新增的补播时段（继承第 3 次权益）"),
    ("B51", "广告块 B51 · 补播协商时段二", _w(12, 50), "首次补播再中断后，客户同意的第二次补播新时段（仍继承 CT-02-E3）"),
    ("B60", "广告块 B60 · 晚间", _w(19, 10), "CT-03 第 2 次履约（合同允许 90% 完整度，待核可确认）"),
    ("B61", "广告块 B61 · 夜间", _w(21, 0), "CT-06 第 1 次履约（演示放错素材）"),
    ("B62", "广告块 B62 · 午后插播", _w(15, 0), "CT-10 名义排期在其 08:00–10:00 窗口之外（演示窗口不符）"),
    ("B70", "广告块 B70 · 黄金时段", _w(20, 0), "CT-08 履约（演示播放中客户换稿）"),
    ("B80", "广告块 B80 · 编排备用块", _w(16, 0), "编排备用空块：移动中间广告 / 占用最后一次权益演示"),
    ("B81", "广告块 B81 · 午后咖啡", _w(13, 0), "CT-09 第 1 次履约（已对旧稿完成试听，演示晚改重做）"),
    ("B82", "广告块 B82 · 傍晚咖啡", _w(18, 30), "CT-09 第 2 次履约（同上）"),
]

# material seed: id, contract, version, file, dur, freq, review(approved/reviewer/at/note),
# client(signer/at) or None, lifecycle, created_at
MATERIALS_SEED = [
    ("M-MILK-OLD", "CT-01", "v1 旧稿", "星辰鲜乳_30s_v1.wav", 30, 440.0,
     ("approved", "review-1", _w(9, 20), "审看合规：文案与食品资质一致，无竞争类别冲突表述"),
     ("星辰乳业 市场部 周敏", _w(9, 30)), "active", _w(9, 0)),
    ("M-MILK-NEW", "CT-01", "v2 新稿", "星辰鲜乳_30s_v2_客户新稿.wav", 30, 523.25,
     ("approved", "review-1", _w(9, 50), "审看合规：新稿促销口径已核对，签名留存；客户签认于 11:00 到达"),
     None, "candidate", _w(9, 40)),
    ("M-HX-1", "CT-02", "v1 购车季", "恒信汽车_30s_购车季.wav", 30, 392.0,
     ("approved", "review-1", _w(6, 50), "审看合规：价格与金融方案表述与合同附件一致"),
     ("恒信汽车 市场总监 李铎", _w(7, 0)), "active", _w(6, 40)),
    ("M-PHARM", "CT-03", "v1 健康日", "康泰药房_30s_健康日.wav", 30, 659.25,
     ("approved", "review-1", _w(11, 0), "审看合规：OTC 宣传语符合规范，无疗效绝对化表述"),
     ("康泰大药房 运营 王药", _w(11, 10)), "active", _w(10, 50)),
    ("M-CY", "CT-04", "v1 轿享", "驰越汽车_30s_都市轿享.wav", 30, 330.0,
     ("approved", "review-1", _w(11, 20), "审看合规"),
     ("驰越汽车 市场部 陈驰", _w(11, 30)), "active", _w(11, 0)),
    ("M-DRINK", "CT-05", "v1 气泡水", "绿洲气泡水_20s_v1.wav", 20, 880.0,
     ("approved", "review-1", _w(11, 25), "审看合规：饮品广告无未成年人诱导"),
     ("绿洲饮品 品牌经理 林洲", _w(11, 35)), "active", _w(11, 10)),
    ("M-HOME", "CT-06", "v1 焕新季", "华灯家居_30s_焕新季.wav", 30, 587.33,
     ("approved", "review-1", _w(11, 40), "审看合规：促销期限与合同有效日期一致"),
     ("华灯家居 营销总监 华灯", _w(11, 45)), "active", _w(11, 20)),
    ("M-YH", "CT-07", "v1 跨界", "远航汽车_30s_跨界出行.wav", 30, 294.0,
     ("approved", "review-1", _w(11, 45), "审看合规"),
     ("远航汽车 市场部 袁航", _w(11, 50)), "active", _w(11, 30)),
    ("M-SPORT-V1", "CT-08", "v1 补给", "悦动运动饮料_30s_v1.wav", 30, 784.0,
     ("approved", "review-1", _w(19, 30), "审看合规"),
     ("悦动饮料 品牌负责人 姚动", _w(19, 40)), "active", _w(19, 20)),
    ("M-COF-V1", "CT-09", "v1 早餐档", "晨光咖啡_15s_v1.wav", 15, 1046.5,
     ("approved", "review-1", _w(11, 50), "审看合规"),
     ("晨光咖啡 加盟运营 晨露", _w(11, 55)), "active", _w(11, 40)),
    ("M-COF-V2", "CT-09", "v2 新稿", "晨光咖啡_15s_v2_换稿.wav", 15, 987.77,
     ("approved", "review-1", _w(11, 40), "审看合规：第二版口播已核对，审看签名齐备；等待客户签认"),
     None, "candidate", _w(11, 35)),
    ("M-PROP", "CT-10", "v1 便民", "环城物业_20s_便民服务.wav", 20, 415.3,
     ("approved", "review-1", _w(9, 0), "审看合规"),
     ("环城物业 客服经理 程环", _w(9, 10)), "active", _w(8, 50)),
]

# slot seed: (id, block, position, kind, title, contract, entitlement_no, status,
#  proposed_by, proposed_at, audition_done_material or None, audition_completed_at)
SLOTS_SEED = [
    *[(f"A{i:02d}", f"B{i:02d}", 0, "ad", f"星辰鲜乳 · 第 {i} 次履约",
       "CT-01", i, "placed", "sales-1", T_ORDER, None, None) for i in range(1, 13)],
    ("A-HX-1", "B20", 0, "ad", "恒信汽车 · 第 1 次履约", "CT-02", 1, "played",
     "sales-1", _w(6, 30), "M-HX-1", _w(7, 20)),
    ("A-HX-2", "B21", 0, "ad", "恒信汽车 · 第 2 次履约", "CT-02", 2, "played",
     "sales-1", _w(6, 31), "M-HX-1", _w(8, 0)),
    ("A-HX-3", "B22", 0, "ad", "恒信汽车 · 第 3 次履约（中断待核）", "CT-02", 3, "played",
     "sales-1", _w(6, 32), "M-HX-1", _w(8, 40)),
    ("A-ADJ-1", "B30", 0, "ad", "驰越汽车 · 第 1 次履约", "CT-04", 1, "placed",
     "sales-2", T_ORDER, None, None),
    ("A-ADJ-2", "B30", 1, "ad", "绿洲气泡水 · 第 1 次履约（竞争类别隔离位）", "CT-05", 1, "placed",
     "sales-2", T_ORDER, None, None),
    ("A-ADJ-3", "B30", 2, "ad", "远航汽车 · 第 1 次履约", "CT-07", 1, "placed",
     "sales-2", T_ORDER, None, None),
    ("A-OVR", "B40", 0, "ad", "康泰药房 · 第 1 次履约（超时撤广告演示）", "CT-03", 1, "placed",
     "sales-1", T_ORDER, None, None),
    ("A-NEAR", "B60", 0, "ad", "康泰药房 · 第 2 次履约（90% 完整度待核）", "CT-03", 2, "placed",
     "sales-1", T_ORDER, None, None),
    ("A-WRONG", "B61", 0, "ad", "华灯家居 · 第 1 次履约（错素材演示）", "CT-06", 1, "placed",
     "sales-1", T_ORDER, None, None),
    ("A-WIN", "B62", 0, "ad", "环城物业 · 第 1 次履约（窗口不符演示）", "CT-10", 1, "placed",
     "sales-1", T_ORDER, None, None),
    ("A-LIVE", "B70", 0, "ad", "悦动运动饮料 · 第 1 次履约（播放中换稿演示）", "CT-08", 1, "placed",
     "sales-1", T_ORDER, None, None),
    ("A-COF-1", "B81", 0, "ad", "晨光咖啡 · 第 1 次履约（旧稿已试听）", "CT-09", 1, "placed",
     "sales-2", T_ORDER, "M-COF-V1", _w(11, 20)),
    ("A-COF-2", "B82", 0, "ad", "晨光咖啡 · 第 2 次履约（旧稿已试听）", "CT-09", 2, "placed",
     "sales-2", T_ORDER, "M-COF-V1", _w(11, 20)),
]

# 历史播出事实（CT-02 早间三次：两次完整合格、一次 15/30 中断待核）
# (slot, playback id via auto, material, start, end, played, ws, we, result, verify,
#  rule_eligible, verifier...)
PLAYBACKS_SEED = [
    ("A-HX-1", "M-HX-1", _w(7, 30), _w(7, 30, 30), 30, _w(7), _w(9),
     "complete", "auto_confirmed", 1, "dir-1", "dir-1", None, None,
     "早间块完整播出 30 秒，在 07:00–09:00 窗口内，素材哈希与合同当前有效素材一致"),
    ("A-HX-2", "M-HX-1", _w(8, 5), _w(8, 5, 30), 30, _w(7), _w(9),
     "complete", "auto_confirmed", 1, "dir-1", "dir-1", None, None,
     "完整播出 30 秒，窗口内，素材一致"),
    ("A-HX-3", "M-HX-1", _w(8, 47), _w(8, 47, 15), 15, _w(7), _w(9),
     "interrupted", "pending", 0, "dir-1", "dir-1", None, None,
     "播放至 15 秒时信号中断（模拟），导播停止；合同要求 100% 完整，生成待核"),
]


def init_ads(path: str | None = None) -> None:
    conn = connect(path)
    try:
        conn.executescript(ADS_SCHEMA)
        if conn.execute("SELECT COUNT(*) AS n FROM ad_meta").fetchone()["n"]:
            return
        seed_ads(conn)
    finally:
        conn.close()


def reset_ads(conn: sqlite3.Connection, actor: dict | None = None, now: float | None = None) -> None:
    """Wipe ad-domain rows (and ad-scoped events/todos) then reseed."""
    conn.executescript(
        """
        DELETE FROM ad_makeups;
        DELETE FROM ad_playbacks;
        DELETE FROM ad_auditions;
        DELETE FROM ad_slots;
        DELETE FROM ad_blocks;
        DELETE FROM ad_materials;
        DELETE FROM ad_entitlements;
        DELETE FROM ad_contracts;
        DELETE FROM ad_meta;
        DELETE FROM events WHERE type LIKE 'ad_%';
        DELETE FROM todos WHERE text LIKE '【广告履约】%';
        """
    )
    seed_ads(conn)
    if actor is not None:
        log_event(conn, now or T_CLOCK_SEED, actor, "ad_reset",
                   "广告履约演示数据已重置为 12-07 10:00 初始快照")


def seed_ads(conn: sqlite3.Connection) -> None:
    now = T_CLOCK_SEED
    with write_tx(conn):
        conn.execute(
            "INSERT INTO ad_meta (id,day_date,protocol,clock_sec) VALUES (1,?,?,?)",
            (AD_DAY, PROTOCOL, float(T_CLOCK_SEED)),
        )
        for (cid, campaign, client, brand, category, windows, purchased, dur, unit,
             min_ratio, require_window, owner) in CONTRACTS_SEED:
            total = purchased * unit
            conn.execute(
                "INSERT INTO ad_contracts (id,campaign,client_name,brand,category,valid_date,"
                "windows_json,purchased_count,fixed_duration_sec,unit_value_yuan,total_amount_yuan,"
                "completeness_json,sales_owner_id,status,created_at_sec) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, campaign, client, brand, category, AD_DAY,
                 json.dumps([{"start": s, "end": e} for s, e in windows], ensure_ascii=False),
                 purchased, dur, unit, total,
                 json.dumps({"min_ratio": min_ratio, "require_window": require_window},
                            ensure_ascii=False),
                 owner, "active", _w(8)),
            )
            for no in range(1, purchased + 1):
                conn.execute(
                    "INSERT INTO ad_entitlements (id,contract_id,no,status) VALUES (?,?,?,?)",
                    (f"{cid}-E{no}", cid, no, "pending"),
                )
        for (mid, cid, ver, fname, dur, freq, review, client, life, created) in MATERIALS_SEED:
            rv_status, rv_by, rv_at, rv_note = review
            h = hash_wav(dur, freq)
            if client:
                signer, signed_at = client
                cstatus, csigner, csig, cat = "signed", signer, f"{signer}·客户签认", signed_at
            else:
                cstatus, csigner, csig, cat = "none", None, None, None
            conn.execute(
                "INSERT INTO ad_materials (id,contract_id,version_label,file_name,content_hash,"
                "duration_sec,freq,review_status,reviewer_id,review_signature,reviewed_at_sec,"
                "review_note,client_status,client_signer,client_signature,client_signed_at_sec,"
                "lifecycle,note,created_at_sec) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, cid, ver, fname, h, dur, freq, rv_status, rv_by,
                 f"顾审·素材审看签名（{rv_status}）", rv_at, rv_note,
                 cstatus, csigner, csig, cat, life,
                 "本地模拟音源，时长为合同固定整秒，不缩短" if cid == "CT-01" else None,
                 created),
            )
        for bid, label, sched, ctx in BLOCKS_SEED:
            conn.execute(
                "INSERT INTO ad_blocks (id,label,scheduled_sec,context,status) VALUES (?,?,?,?,?)",
                (bid, label, sched, ctx, "open"),
            )
        for (sid, bid, pos, kind, title, cid, no, status, proposed_by, proposed_at,
             aud_mat, aud_at) in SLOTS_SEED:
            ent_id = f"{cid}-E{no}" if cid else None
            conn.execute(
                "INSERT INTO ad_slots (id,block_id,position,kind,title,contract_id,entitlement_id,"
                "fulfillment_no,status,proposed_by,proposed_at_sec,created_at_sec) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, bid, pos, kind, title, cid, ent_id, no, status, proposed_by,
                 float(proposed_at), float(proposed_at)),
            )
            if kind == "ad":
                if aud_mat:
                    conn.execute(
                        "INSERT INTO ad_auditions (slot_id,material_id,required_units,done_units,"
                        "status,redo_count,attempts_json,auditor_id,started_at_sec,completed_at_sec,"
                        "updated_at_sec) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (sid, aud_mat, 1, 1, "done", 0,
                         json.dumps([{"material_id": aud_mat, "units": 1, "by": "dir-1",
                                      "at_sec": aud_at}], ensure_ascii=False),
                         "dir-1", aud_at - 60, aud_at, aud_at),
                    )
                else:
                    conn.execute(
                        "INSERT INTO ad_auditions (slot_id,material_id,required_units,done_units,"
                        "status,redo_count,attempts_json,updated_at_sec) VALUES (?,?,?,?,?,?,?,?)",
                        (sid, None, 1, 0, "waiting", 0, "[]", float(proposed_at)),
                    )
        # 历史播出事实
        for (sid, mid, start, end, played, ws, we, result, verify, elig,
             started_by, stopped_by, vby, vat, note) in PLAYBACKS_SEED:
            mat = next(m for m in MATERIALS_SEED if m[0] == mid)
            cid = next(s[5] for s in SLOTS_SEED if s[0] == sid)
            no = next(s[6] for s in SLOTS_SEED if s[0] == sid)
            block_id = next(s[1] for s in SLOTS_SEED if s[0] == sid)
            h = hash_wav(mat[4], mat[5])
            cur = conn.execute(
                "SELECT id FROM ad_materials WHERE contract_id=? AND lifecycle='active' LIMIT 1",
                (cid,),
            ).fetchone()
            conn.execute(
                "INSERT INTO ad_playbacks (slot_id,contract_id,entitlement_id,block_id,"
                "bound_material_id,played_material_id,played_material_hash,played_file_name,"
                "planned_duration_sec,actual_start_sec,actual_end_sec,played_sec,"
                "window_start_sec,window_end_sec,in_window,ratio,material_match,result,"
                "verify_status,rule_eligible,started_by,stopped_by,verify_by,verified_at_sec,"
                "verify_note,note,created_at_sec) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, cid, f"{cid}-E{no}", block_id, cur["id"] if cur else mid, mid, h, mat[3],
                 mat[4], float(start), float(end), float(played), ws, we, 1,
                 round(played / mat[4], 4), 1, result, verify, elig,
                 started_by, stopped_by, vby, vat, None, note, float(end)),
            )
            ent_status = "qualified" if verify == "auto_confirmed" else "verifying"
            conn.execute("UPDATE ad_entitlements SET status=? WHERE id=?",
                         (ent_status, f"{cid}-E{no}"))
        # 广告域事件（写入主 events 表，type 以 ad_ 前缀）
        seed_events = [
            (T_ORDER, "prod-1", "沈婧", "ad_plan",
             "10:00 完成次日（2026-12-07）广告编排：星辰乳业 CT-01 的 12 次履约分处 B01–B12 "
             "共 12 个不相邻广告块；旧素材 M-MILK-OLD 已审看签名并客户签认。", None),
            (_w(9, 50), "review-1", "顾审", "ad_review",
             "素材审看员顾审完成星辰新稿 M-MILK-NEW（v2）合规审看并签名；客户签认待 11:00 到达。", None),
            (_w(8, 47, 15), "dir-1", "赵野", "ad_play_pending",
             "A-HX-3 恒信汽车第 3 次履约播放 15/30 秒中断，生成待核单；原失败事实保留。", "A-HX-3"),
            (_w(11, 20), "dir-1", "赵野", "ad_audition_done",
             "导播完成晨光咖啡旧稿 M-COF-V1 两条（A-COF-1/A-COF-2）最终试听，各 1 个工作单位。", None),
            (T_ORDER, "system", "系统", "ad_protocol",
             "绑定协议：临播绑定——制单只锁合同权益与候选素材集合；最终素材在 11:55 临播准备时"
             "解析并逐条试听，不提前锁定、不产生提前试听作废。", None),
        ]
        for at, aid, aname, etype, msg, sid in seed_events:
            conn.execute(
                "INSERT INTO events (at_sec,actor_id,actor_name,type,segment_id,message)"
                " VALUES (?,?,?,?,?,?)",
                (float(at), aid, aname, etype, sid, msg),
            )
        # 广告相关待办（写入主 todos 表，带固定前缀，交班页也可见）
        seed_todos = [
            (T_ORDER, "【广告履约】11:55 临播准备：解析星辰 12 条最终素材并逐条试听，"
                      "每条 1 个可推进工作单位（共 12），不得用缩短音频掩盖", "dir-1", 1),
            (_w(8, 47, 15), "【广告履约】CT-02 恒信汽车第 3 次履约 A-HX-3 中断 15/30 秒待核："
                            "核单员按合同 100% 完整规则裁定，不合格则形成 40 元缺口并走补播协商",
             "verify-1", 1),
        ]
        for at, text, by, auto in seed_todos:
            conn.execute(
                "INSERT INTO todos (text,segment_id,created_by,created_at_sec,status,auto)"
                " VALUES (?,?,?,?,'open',?)",
                (text, None, by, float(at), auto),
            )


# ---------------------------------------------------------------- pure rules

def parse_json(raw: Any, default: Any) -> Any:
    if isinstance(raw, (list, dict)):
        return raw
    try:
        return json.loads(raw or default)
    except (ValueError, TypeError):
        return default


def ad_clock(conn: sqlite3.Connection) -> float:
    row = conn.execute("SELECT clock_sec FROM ad_meta WHERE id=1").fetchone()
    return float(row["clock_sec"]) if row else float(T_CLOCK_SEED)


def windows_of(contract: dict) -> list[dict]:
    return parse_json(contract.get("windows_json"), [])


def rule_of(contract: dict) -> dict:
    return parse_json(contract.get("completeness_json"),
                      {"min_ratio": 1.0, "require_window": True})


def in_any_window(windows: list[dict], sec: float, end_sec: float | None = None) -> tuple[bool, dict | None]:
    for w in windows:
        ws, we = int(w["start"]), int(w["end"])
        if end_sec is None:
            if ws <= sec < we:
                return True, {"start": ws, "end": we}
        elif sec >= ws and end_sec <= we + 0.001:
            return True, {"start": ws, "end": we}
    # 找到发生重叠但不满足完整性的窗口，便于给出不符原因
    for w in windows:
        ws, we = int(w["start"]), int(w["end"])
        if ws <= sec < we or (end_sec is not None and sec < we and end_sec > ws):
            return False, {"start": ws, "end": we}
    return False, None


def resolve_material(conn: sqlite3.Connection, contract_id: str) -> dict | None:
    """Current valid material for a contract: review-approved + client-signed + active.

    Content identity is the hash of the generated WAV; renaming the file does
    not change it.
    """
    row = conn.execute(
        "SELECT * FROM ad_materials WHERE contract_id=? AND review_status='approved' "
        "AND client_status='signed' AND lifecycle='active' "
        "ORDER BY client_signed_at_sec DESC, created_at_sec DESC LIMIT 1",
        (contract_id,),
    ).fetchone()
    return dict(row) if row else None


def adjacency_violations(slots: list[dict]) -> list[dict]:
    """Consecutive *active* ad slots with no program slot between must differ in category.

    ``slots`` must already be ordered by position within one block; category is
    attached by the caller via ``category``/``brand`` fields. Played/removed
    slots are history and do not participate in the upcoming-break adjacency
    check; a program slot physically between two ads separates them.
    """
    out: list[dict] = []
    active_status = {"proposed", "placed", "playing"}
    ads = [s for s in slots if s["kind"] == "ad" and s.get("status") in active_status]
    for a, b in zip(ads, ads[1:]):
        # 只有在有序列表中物理相邻（中间没有 program/历史段）才构成广告邻接
        ia, ib = slots.index(a), slots.index(b)
        if ib != ia + 1:
            continue
        if a.get("category") and a["category"] == b.get("category"):
            out.append({
                "block_id": a["block_id"],
                "slot_ids": [a["id"], b["id"]],
                "positions": [a["position"], b["position"]],
                "category": a["category"],
                "brand_a": a.get("brand"), "brand_b": b.get("brand"),
                "title_a": a["title"], "title_b": b["title"],
                "message": f"相邻广告竞争类别相同（{a['category']}）："
                           f"{a.get('brand')} 与 {b.get('brand')} 不得在同一广告块相邻",
            })
    return out


def contract_accounting(conn: sqlite3.Connection, c: dict) -> dict:
    ents = [dict(r) for r in conn.execute(
        "SELECT * FROM ad_entitlements WHERE contract_id=? ORDER BY no", (c["id"],))]
    qual = sum(1 for e in ents if e["status"] == "qualified")
    verifying = sum(1 for e in ents if e["status"] == "verifying")
    failed = sum(1 for e in ents if e["status"] == "failed")
    pending_verify = conn.execute(
        "SELECT COUNT(*) AS n FROM ad_playbacks WHERE contract_id=? AND verify_status='pending'",
        (c["id"],)).fetchone()["n"]
    unit = int(c["unit_value_yuan"])
    purchased = int(c["purchased_count"])
    gap = purchased - qual
    return {
        "contract_id": c["id"],
        "purchased_count": purchased,
        "unit_value_yuan": unit,
        "total_amount_yuan": int(c["total_amount_yuan"]),
        "qualified_count": qual,
        "verifying_count": verifying,
        "failed_entitlement_count": failed,
        "pending_verify_count": pending_verify,
        "gap_count": max(0, gap),
        "earned_yuan": qual * unit,
        "gap_value_yuan": max(0, gap) * unit,
        "fully_fulfilled": qual >= purchased,
        "entitlements": ents,
    }


def work_accounting(conn: sqlite3.Connection) -> dict:
    """Headline 12-slot audition work accounting for CT-01 under both protocols."""
    main_ids = [f"A{i:02d}" for i in range(1, 13)]
    placeholders = ",".join("?" * len(main_ids))
    rows = conn.execute(
        f"SELECT a.* FROM ad_auditions a JOIN ad_slots s ON s.id=a.slot_id "
        f"WHERE s.id IN ({placeholders})", main_ids).fetchall()
    done_units = sum(int(r["done_units"]) for r in rows)
    required_units = sum(int(r["required_units"]) for r in rows)
    completed = sum(1 for r in rows if r["status"] == "done")
    resolved = sum(1 for r in rows if r["material_id"] is not None)
    redo = sum(int(r["redo_count"]) for r in rows)
    return {
        "protocol": PROTOCOL,
        "slot_count": 12,
        "timeline": {
            "order_at_sec": T_ORDER,
            "material_change_at_sec": T_CHANGE,
            "final_audition_start_at_sec": T_AUDITION_START,
        },
        # 选定协议（临播绑定）的真实工单
        "deferred": {
            "required_units": required_units,
            "done_units": done_units,
            "remaining_units": max(0, required_units - done_units),
            "completed_slots": completed,
            "resolved_slots": resolved,
            "redo_units": redo,
            "total_work_units": required_units + redo,
            "note": "10:00 排单只绑权益与候选集；11:00 换稿不产生作废试听；"
                    "11:55 解析最终素材后每条试听 1 单位，共 12 单位，临播岗位承担等待。",
        },
        # 对照路线（制单绑定）的确定性测算，不建第二套播单
        "lock_reference": {
            "early_audited_units": 12,
            "early_at_sec": T_ORDER,
            "redo_units_required": 12,
            "total_work_units": 24,
            "wasted_units": 12,
            "note": "若 10:00 制单即锁定旧素材并试听 12 条，11:00 停旧后必须找出这 12 条"
                    "已完成试听并对新素材重做，合计 24 个工作单位、12 个作废。",
        },
    }


# ---------------------------------------------------------------- state view

def _material_view(r: sqlite3.Row, hash_groups: dict[str, int]) -> dict:
    m = dict(r)
    m["same_content_count"] = hash_groups.get(m["content_hash"], 1)
    m["audio_url"] = f"/api/ads/audio/{m['id']}/tone.wav"
    m["duration_label"] = f"{m['duration_sec']}s（合同固定整秒）"
    m["review_signature_ok"] = bool(m["review_signature"])
    m["client_signed_ok"] = m["client_status"] == "signed"
    return m


def build_ads_state(conn: sqlite3.Connection, user: dict | None = None) -> dict:
    clock = ad_clock(conn)
    contracts = [dict(r) for r in conn.execute("SELECT * FROM ad_contracts ORDER BY id")]
    cbyid = {c["id"]: c for c in contracts}
    for c in contracts:
        c["windows"] = windows_of(c)
        c["rule"] = rule_of(c)
        c["accounting"] = contract_accounting(conn, c)
        owner = conn.execute("SELECT name FROM users WHERE id=?", (c["sales_owner_id"],)).fetchone()
        c["sales_owner_name"] = owner["name"] if owner else c["sales_owner_id"]

    materials = [dict(r) for r in conn.execute("SELECT * FROM ad_materials ORDER BY contract_id, id")]
    hash_groups: dict[str, int] = {}
    for m in materials:
        hash_groups[m["content_hash"]] = hash_groups.get(m["content_hash"], 0) + 1
    material_views = [_material_view(m, hash_groups) for m in materials]
    mbyid = {m["id"]: m for m in material_views}

    blocks = [dict(r) for r in conn.execute("SELECT * FROM ad_blocks ORDER BY scheduled_sec, id")]
    slots = [dict(r) for r in conn.execute("SELECT * FROM ad_slots ORDER BY block_id, position, id")]
    auditions = [dict(r) for r in conn.execute("SELECT * FROM ad_auditions ORDER BY id")]
    aud_by_slot = {a["slot_id"]: a for a in auditions}
    plays = [dict(r) for r in conn.execute("SELECT * FROM ad_playbacks ORDER BY id")]
    makeups = [dict(r) for r in conn.execute("SELECT * FROM ad_makeups ORDER BY requested_at_sec, id")]

    # attach contract/category/brand + resolved material + audition to slots
    slots_by_block: dict[str, list[dict]] = {}
    for s in slots:
        c = cbyid.get(s["contract_id"]) if s["contract_id"] else None
        s["category"] = c["category"] if c else None
        s["brand"] = c["brand"] if c else None
        s["client_name"] = c["client_name"] if c else None
        s["contract"] = {k: c[k] for k in ("id", "brand", "category", "client_name",
                                          "fixed_duration_sec", "unit_value_yuan")} if c else None
        resolved = resolve_material(conn, s["contract_id"]) if c else None
        s["resolved_material"] = (
            {"id": resolved["id"], "file_name": resolved["file_name"],
             "content_hash": resolved["content_hash"], "version_label": resolved["version_label"]}
            if resolved else None
        )
        aud = aud_by_slot.get(s["id"])
        s["audition"] = aud
        if aud and aud["material_id"]:
            am = mbyid.get(aud["material_id"])
            s["audition_material"] = (
                {"id": am["id"], "file_name": am["file_name"], "content_hash": am["content_hash"]}
                if am else {"id": aud["material_id"]}
            )
        else:
            s["audition_material"] = None
        # 准备就绪：最终素材与已完成试听一致、素材仍为当前有效
        audition_ok = (
            aud is not None and aud["status"] == "done" and aud["material_id"]
            and resolved is not None and aud["material_id"] == resolved["id"]
        )
        s["prep_ready"] = bool(
            s["kind"] == "ad" and s["status"] in ("proposed", "placed")
            and audition_ok and resolved is not None
        )
        slots_by_block.setdefault(s["block_id"], []).append(s)

    block_views = []
    all_violations: list[dict] = []
    for b in blocks:
        bs = sorted(slots_by_block.get(b["id"], []), key=lambda x: (x["position"], x["id"]))
        # 重新编号视图顺序（position 可能在移动后不连续）
        violations = adjacency_violations(bs)
        all_violations.extend(violations)
        b["slots"] = bs
        b["violations"] = violations
        b["ad_count"] = sum(1 for s in bs if s["kind"] == "ad" and s["status"] != "removed")
        block_views.append(b)

    # playbacks view enrich
    pb_views = []
    for p in plays:
        pv = dict(p)
        slot = next((s for s in slots if s["id"] == p["slot_id"]), None)
        pv["slot_title"] = slot["title"] if slot else p["slot_id"]
        c = cbyid.get(p["contract_id"])
        pv["brand"] = c["brand"] if c else None
        pv["category"] = c["category"] if c else None
        pm = mbyid.get(p["played_material_id"])
        pv["played_hash_short"] = (p["played_material_hash"] or "")[:10]
        pv["played_audio_url"] = f"/api/ads/audio/{p['played_material_id']}/tone.wav"
        pv["result_label"] = RESULT_LABEL.get(p["result"], p["result"])
        pv["verify_label"] = VERIFY_LABEL.get(p["verify_status"], p["verify_status"])
        pv["actual_duration_sec"] = round(float(p["actual_end_sec"]) - float(p["actual_start_sec"]), 2)
        pb_views.append(pv)

    mk_views = []
    for m in makeups:
        mv = dict(m)
        c = cbyid.get(m["contract_id"])
        mv["brand"] = c["brand"] if c else None
        mv["slot"] = next((s for s in slots if s["id"] == m["slot_id"]), None)
        mv["block_label"] = next((b["label"] for b in blocks if b["id"] == m["block_id"]), m["block_id"])
        mk_views.append(mv)

    events = []
    for r in conn.execute(
        "SELECT * FROM events WHERE type LIKE 'ad_%' ORDER BY id DESC LIMIT 150"
    ).fetchall():
        e = dict(r)
        try:
            e["detail"] = json.loads(e.pop("detail_json") or "null")
        except ValueError:
            e["detail"] = None
        events.append(e)
    events.reverse()

    ad_todos = [dict(r) for r in conn.execute(
        "SELECT t.*, u.name AS creator_name FROM todos t "
        "LEFT JOIN users u ON u.id=t.created_by "
        "WHERE t.text LIKE '【广告履约】%' ORDER BY t.status, t.id")]

    wa = work_accounting(conn)
    open_makeups = [m for m in mk_views if m["status"] in ("requested", "scheduled")]
    pending_verifies = [p for p in pb_views if p["verify_status"] == "pending"]
    open_ad_todos = [t for t in ad_todos if t["status"] == "open"]
    return {
        "protocol": PROTOCOL,
        "day_date": AD_DAY,
        "clock_sec": clock,
        "clock_text": fmt_hms(clock),
        "binding_note": "临播绑定（deferred）：制单锁定合同权益与候选素材集合；11:55 临播准备时"
                        "解析当前有效素材并试听。最终素材、审看与试听完成情况在各页实时可见。",
        "work_accounting": wa,
        "contracts": contract_views(contracts),
        "materials": material_views,
        "blocks": block_views,
        "slots": slots,
        "auditions": [dict(r) for r in auditions],
        "playbacks": pb_views,
        "verifications": pending_verifies,
        "makeups": mk_views,
        "events": events,
        "todos": ad_todos,
        "summary": {
            "contract_count": len(contracts),
            "block_count": len(blocks),
            "slot_count": len([s for s in slots if s["kind"] == "ad"]),
            "adjacency_violation_count": len(all_violations),
            "pending_verify_count": len(pending_verifies),
            "open_makeup_count": len(open_makeups),
            "open_todo_count": len(open_ad_todos),
            "audition_done_total": sum(1 for a in auditions if a["status"] == "done"),
            "audition_total": len(auditions),
            "money_earned_yuan": sum(int(c["accounting"]["earned_yuan"]) for c in contracts),
            "money_gap_yuan": sum(int(c["accounting"]["gap_value_yuan"]) for c in contracts),
        },
    }


def contract_views(contracts: list[dict]) -> list[dict]:
    return contracts


# ---------------------------------------------------------------- API models

class ClockIn(BaseModel):
    sec: int = Field(ge=0, le=86399)


class MaterialRegisterIn(BaseModel):
    contract_id: str
    version_label: str = Field(min_length=1, max_length=80)
    file_name: str = Field(min_length=1, max_length=200)
    freq: float = Field(default=523.25, ge=100, le=2000)


class ReviewIn(BaseModel):
    approved: bool
    note: str | None = None
    signature: str | None = None


class ClientApproveIn(BaseModel):
    signer: str | None = None
    note: str | None = None


class RenameIn(BaseModel):
    file_name: str = Field(min_length=1, max_length=200)


class SlotCreateIn(BaseModel):
    block_id: str
    kind: str = "ad"
    contract_id: str | None = None
    entitlement_no: int | None = Field(default=None, ge=1, le=99)
    title: str | None = Field(default=None, max_length=200)
    position: int | None = Field(default=None, ge=0, le=999)


class ReorderIn(BaseModel):
    block_id: str
    ordered_slot_ids: list[str]


class MoveIn(BaseModel):
    slot_id: str
    block_id: str
    position: int | None = Field(default=None, ge=0, le=999)


class ProgramIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    position: int | None = Field(default=None, ge=0, le=999)


class WithdrawIn(BaseModel):
    reason: str | None = None


class AdvanceIn(BaseModel):
    units: int = Field(default=1, ge=1, le=10)


class ResolveIn(BaseModel):
    slot_ids: list[str] | None = None


class PlayStartIn(BaseModel):
    slot_id: str
    material_id: str | None = None


class PlayStopIn(BaseModel):
    played_sec: float | None = Field(default=None, ge=0, le=7200)
    note: str | None = None


class VerifyIn(BaseModel):
    decision: str = Field(pattern="^(confirmed|rejected)$")
    note: str | None = None


class MakeupIn(BaseModel):
    contract_id: str
    entitlement_id: str | None = None
    makeup_id: str | None = None
    block_id: str
    reason: str = Field(min_length=1, max_length=500)
    client_agreed: bool = False
    client_note: str | None = None


# ---------------------------------------------------------------- router

ads_router = APIRouter(prefix="/api/ads", tags=["ads"])


def _get_contract(c: sqlite3.Connection, cid: str) -> dict:
    row = c.execute("SELECT * FROM ad_contracts WHERE id=?", (cid,)).fetchone()
    if not row:
        raise HTTPException(404, f"合同 {cid} 不存在")
    return dict(row)


def _get_slot(c: sqlite3.Connection, sid: str) -> dict:
    row = c.execute("SELECT * FROM ad_slots WHERE id=?", (sid,)).fetchone()
    if not row:
        raise HTTPException(404, f"广告段 {sid} 不存在")
    return dict(row)


def _violations_for_block(c: sqlite3.Connection, block_id: str) -> list[dict]:
    rows = [dict(r) for r in c.execute(
        "SELECT s.*, ct.category AS category, ct.brand AS brand FROM ad_slots s "
        "LEFT JOIN ad_contracts ct ON ct.id=s.contract_id "
        "WHERE s.block_id=? ORDER BY s.position, s.id", (block_id,))]
    return adjacency_violations(rows)


@ads_router.get("/state")
def ads_state(user=Depends(current_user)):
    c = connect()
    try:
        return build_ads_state(c, user)
    finally:
        c.close()


@ads_router.post("/clock/set")
def ads_clock(body: ClockIn, user=Depends(require("producer", "sales", "director", "reviewer", "verifier"))):
    c = connect()
    try:
        with write_tx(c):
            c.execute("UPDATE ad_meta SET clock_sec=? WHERE id=1", (float(body.sec),))
            log_event(c, float(body.sec), user, "ad_clock",
                       f"广告演示时钟调整为 {fmt_hms(body.sec)}（{AD_DAY}）")
        return {"ok": True, "clock_sec": body.sec, "clock_text": fmt_hms(body.sec)}
    finally:
        c.close()


@ads_router.post("/reset")
def ads_reset(user=Depends(require("producer", "sales", "director", "reviewer", "verifier"))):
    c = connect()
    try:
        # reset_ads 内部使用 executescript（会隐式提交）与独立写事务，不能再外包 write_tx
        reset_ads(c, user, ad_clock(c))
        return {"ok": True}
    finally:
        c.close()


# ------------------------------------------------------------ materials
@ads_router.post("/materials/register")
def register_material(body: MaterialRegisterIn,
                      user=Depends(require("reviewer", "producer", "sales"))):
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            contract = _get_contract(c, body.contract_id)
            mid = "M-" + uuid.uuid4().hex[:8].upper()
            h = hash_wav(int(contract["fixed_duration_sec"]), float(body.freq))
            c.execute(
                "INSERT INTO ad_materials (id,contract_id,version_label,file_name,content_hash,"
                "duration_sec,freq,review_status,client_status,lifecycle,created_at_sec) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (mid, body.contract_id, body.version_label, body.file_name, h,
                 int(contract["fixed_duration_sec"]), float(body.freq),
                 "pending", "none", "candidate", now),
            )
            log_event(c, now, user, "ad_material_register",
                      f"登记新素材 {body.file_name}（{body.version_label}）→ 合同 {body.contract_id}，"
                      f"内容哈希 {h[:10]}…，时长 {contract['fixed_duration_sec']}s 与合同固定整秒一致；"
                      "待审看员审看签名")
            return {"ok": True, "material_id": mid, "content_hash": h}
    finally:
        c.close()


@ads_router.post("/materials/{mid}/review")
def review_material(mid: str, body: ReviewIn, user=Depends(require("reviewer"))):
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            m = c.execute("SELECT * FROM ad_materials WHERE id=?", (mid,)).fetchone()
            if not m:
                raise HTTPException(404, "素材不存在")
            m = dict(m)
            sig = body.signature or f"{user['name']}·素材审看签名"
            if body.approved:
                c.execute(
                    "UPDATE ad_materials SET review_status='approved',reviewer_id=?,"
                    "review_signature=?,reviewed_at_sec=?,review_note=? WHERE id=?",
                    (user["id"], sig, now, body.note or "内容合规，审看通过并签名", mid),
                )
                log_event(c, now, user, "ad_review",
                          f"素材审看员 {user['name']} 审看通过「{m['file_name']}」并签名"
                          f"（{sig}）：{body.note or '内容合规'}", m["contract_id"])
            else:
                c.execute(
                    "UPDATE ad_materials SET review_status='rejected',reviewer_id=?,"
                    "review_signature=?,reviewed_at_sec=?,review_note=?,lifecycle='candidate' WHERE id=?",
                    (user["id"], sig, now, body.note or "审看驳回", mid),
                )
                log_event(c, now, user, "ad_review_reject",
                          f"素材审看员 {user['name']} 驳回「{m['file_name']}」：{body.note or '不合规'}",
                          m["contract_id"])
            return {"ok": True}
    finally:
        c.close()


@ads_router.post("/materials/{mid}/client-approve")
def client_approve_material(mid: str, body: ClientApproveIn,
                             user=Depends(require("reviewer", "sales"))):
    """Record client sign-off for a reviewed material and switch the contract to it.

    The previous active material is stopped (停旧). Completed auditions against
    the stopped material are found and marked for redo — the late-change redo
    rule works even under deferred binding if audition already finished.
    """
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            m = c.execute("SELECT * FROM ad_materials WHERE id=?", (mid,)).fetchone()
            if not m:
                raise HTTPException(404, "素材不存在")
            m = dict(m)
            if m["review_status"] != "approved":
                raise HTTPException(409, "该素材尚未通过素材审看员的合规审看与签名，"
                                         "不能记录客户签认；合同签过也不能跳过素材审看")
            signer = body.signer or f"{m['contract_id']} 客户授权代表"
            c.execute(
                "UPDATE ad_materials SET client_status='signed',client_signer=?,"
                "client_signature=?,client_signed_at_sec=?,lifecycle='active' WHERE id=?",
                (signer, f"{signer}·客户签认", now, mid),
            )
            stopped = [dict(r) for r in c.execute(
                "SELECT * FROM ad_materials WHERE contract_id=? AND id<>? AND lifecycle='active'",
                (m["contract_id"], mid))]
            for old in stopped:
                c.execute("UPDATE ad_materials SET lifecycle='stopped' WHERE id=?", (old["id"],))
            # 找出已完成但绑定在被停旧素材上的试听，置为需重做
            redos = []
            aud_rows = []
            if stopped:
                placeholders = ",".join("?" * len(stopped))
                aud_rows = c.execute(
                    "SELECT a.*, s.id AS slot_id, s.title AS slot_title FROM ad_auditions a "
                    "JOIN ad_slots s ON s.id=a.slot_id "
                    f"WHERE s.contract_id=? AND a.status='done' AND a.material_id IN ({placeholders})",
                    [m["contract_id"], *[o["id"] for o in stopped]],
                ).fetchall()
            for a in aud_rows:
                a = dict(a)
                attempts = parse_json(a["attempts_json"], [])
                attempts.append({"material_id": a["material_id"], "units": int(a["done_units"]),
                                 "by": a["auditor_id"], "at_sec": a["completed_at_sec"],
                                 "invalidated_by": "material_stopped"})
                c.execute(
                    "UPDATE ad_auditions SET status='redo',done_units=0,redo_count=redo_count+1,"
                    "material_id=?,attempts_json=?,updated_at_sec=? WHERE id=?",
                    (mid, json.dumps(attempts, ensure_ascii=False), now, a["id"]),
                )
                redos.append({"audition_id": a["id"], "slot_id": a["slot_id"],
                              "slot_title": a["slot_title"]})
                c.execute(
                    "INSERT INTO todos (text,segment_id,created_by,created_at_sec,status,auto) "
                    "VALUES (?,?,?,?, 'open',1)",
                    (f"【广告履约】{a['slot_id']}「{a['slot_title']}」已完成的旧素材试听因换稿作废，"
                     f"需对新素材 {m['file_name']} 重做 1 个试听单位", None, user["id"], now),
                )
            log_event(
                c, now, user, "ad_material_switch",
                f"客户批准新素材「{m['file_name']}」（{m['version_label']}，签认人 {signer}）并停旧："
                + ("、".join(o["file_name"] for o in stopped) if stopped else "无在役旧素材")
                + (f"；已找出 {len(redos)} 条完成试听需重做" if redos else
                   "；12 条主广告尚未解析试听，临播时直接解析新素材，不产生作废工作量"),
                m["contract_id"],
                json.dumps({"new_material": mid, "stopped": [o["id"] for o in stopped],
                            "redo": redos}, ensure_ascii=False),
            )
            return {"ok": True, "new_material_id": mid,
                    "stopped_material_ids": [o["id"] for o in stopped],
                    "redo_auditions": redos}
    finally:
        c.close()


@ads_router.post("/materials/{mid}/rename")
def rename_material(mid: str, body: RenameIn,
                     user=Depends(require("reviewer", "producer", "sales"))):
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            m = c.execute("SELECT * FROM ad_materials WHERE id=?", (mid,)).fetchone()
            if not m:
                raise HTTPException(404, "素材不存在")
            old = m["file_name"]
            if body.file_name == old:
                return {"ok": True, "changed": False, "content_hash": m["content_hash"]}
            c.execute("UPDATE ad_materials SET file_name=? WHERE id=?", (body.file_name, mid))
            log_event(c, now, user, "ad_material_rename",
                      f"素材文件改名：{old} → {body.file_name}；内容哈希 {m['content_hash'][:10]}… "
                      "保持不变，仍按同一素材核单与试听（同素材改名不算新素材、不改变合格次数）",
                      m["contract_id"])
            return {"ok": True, "changed": True, "content_hash": m["content_hash"]}
    finally:
        c.close()


# ------------------------------------------------------------ orchestration
@ads_router.post("/slots")
def create_slot(body: SlotCreateIn, user=Depends(require("sales", "producer"))):
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            block = c.execute("SELECT * FROM ad_blocks WHERE id=?", (body.block_id,)).fetchone()
            if not block:
                raise HTTPException(404, f"广告块 {body.block_id} 不存在")
            if body.kind == "program":
                if not body.title:
                    raise HTTPException(422, "补入节目段需要标题")
                sid = "A-P" + uuid.uuid4().hex[:6].upper()
                pos = body.position if body.position is not None else _next_position(c, body.block_id)
                c.execute(
                    "INSERT INTO ad_slots (id,block_id,position,kind,title,status,"
                    "proposed_by,proposed_at_sec,created_at_sec) VALUES (?,?,?,?,?,?,?,?,?)",
                    (sid, body.block_id, pos, "program", body.title, "placed",
                     user["id"], now, now),
                )
                log_event(c, now, user, "ad_program_insert",
                          f"向 {block['label']} 补入节目段「{body.title}」，已重新检查相邻广告关系",
                          body.block_id)
                return {"ok": True, "slot_id": sid}
            if not body.contract_id:
                raise HTTPException(422, "广告段必须指定合同（每份广告段只能对应一份合同的一次履约）")
            contract = _get_contract(c, body.contract_id)
            ent = None
            if body.entitlement_no is not None:
                ent = c.execute(
                    "SELECT * FROM ad_entitlements WHERE contract_id=? AND no=?",
                    (body.contract_id, body.entitlement_no)).fetchone()
                if not ent:
                    raise HTTPException(404, f"合同 {body.contract_id} 没有第 {body.entitlement_no} 次权益")
            else:
                ent = c.execute(
                    "SELECT * FROM ad_entitlements WHERE contract_id=? ORDER BY no LIMIT 1",
                    (body.contract_id,)).fetchone()
            if not ent:
                raise HTTPException(409, f"合同 {body.contract_id} 没有可占用的履约权益")
            ent = dict(ent)
            active = c.execute(
                "SELECT id FROM ad_slots WHERE entitlement_id=? AND kind='ad' "
                "AND status IN ('proposed','placed','playing')", (ent["id"],)).fetchone()
            if active:
                raise HTTPException(409,
                                    f"合同 {contract['brand']} 第 {ent['no']} 次（最后/指定）权益已被广告段 "
                                    f"{active['id']} 占用：同一合同的一次具体履约不能被两人/两段重复占用")
            sid = "A-N" + uuid.uuid4().hex[:8].upper()
            pos = body.position if body.position is not None else _next_position(c, body.block_id)
            title = body.title or f"{contract['brand']} · 第 {ent['no']} 次履约"
            status = "proposed" if user["role"] == "sales" else "placed"
            try:
                c.execute(
                    "INSERT INTO ad_slots (id,block_id,position,kind,title,contract_id,"
                    "entitlement_id,fulfillment_no,status,proposed_by,proposed_at_sec,created_at_sec) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, body.block_id, pos, "ad", title, body.contract_id, ent["id"], ent["no"],
                     status, user["id"], now, now),
                )
                c.execute(
                    "INSERT INTO ad_auditions (slot_id,material_id,required_units,done_units,"
                    "status,attempts_json,updated_at_sec) VALUES (?,?,1,0,'waiting','[]',?)",
                    (sid, None, now))
            except sqlite3.IntegrityError:
                raise HTTPException(409, "该履约权益已有在排广告段（唯一占用冲突）")
            log_event(c, now, user, "ad_slot_propose",
                      f"{user['name']}（{('销售' if user['role']=='sales' else '制片编排')}）"
                      f"在 {block['label']} 提议/排入 {title}，占用 {ent['id']} 权益", sid)
            return {"ok": True, "slot_id": sid, "entitlement_id": ent["id"],
                    "violations": _violations_for_block(c, body.block_id)}
    finally:
        c.close()


def _next_position(c: sqlite3.Connection, block_id: str) -> int:
    row = c.execute("SELECT COALESCE(MAX(position),-1)+1 AS p FROM ad_slots WHERE block_id=?",
                    (block_id,)).fetchone()
    return int(row["p"])


def _ordered_ids(c: sqlite3.Connection, block_id: str) -> list[str]:
    return [r["id"] for r in c.execute(
        "SELECT id FROM ad_slots WHERE block_id=? ORDER BY position,id", (block_id,))]


def _renumber(c: sqlite3.Connection, block_id: str, ordered_ids: list[str]) -> None:
    for pos, sid in enumerate(ordered_ids):
        c.execute("UPDATE ad_slots SET position=? WHERE id=? AND block_id=?",
                  (pos, sid, block_id))


def _insert_index(position: int | None, length: int) -> int:
    if position is None:
        return length
    return max(0, min(int(position), length))


@ads_router.post("/slots/reorder")
def reorder_slots(body: ReorderIn, user=Depends(require("producer"))):
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            rows = c.execute("SELECT id FROM ad_slots WHERE block_id=?", (body.block_id,)).fetchall()
            current = sorted(r["id"] for r in rows)
            if sorted(body.ordered_slot_ids) != current:
                raise HTTPException(409, "调序只能覆盖该广告块内现有段，不得遗漏、加入或跨块")
            for pos, sid in enumerate(body.ordered_slot_ids):
                c.execute("UPDATE ad_slots SET position=? WHERE id=?", (pos, sid))
            violations = _violations_for_block(c, body.block_id)
            b = c.execute("SELECT label FROM ad_blocks WHERE id=?", (body.block_id,)).fetchone()
            log_event(c, now, user, "ad_reorder",
                      f"重新编排 {b['label'] if b else body.block_id} 顺序，已重新检查相邻关系："
                      + ("；".join(v["message"] for v in violations) if violations else "无同竞争类别相邻"),
                      body.block_id,
                      json.dumps({"violations": violations}, ensure_ascii=False))
            return {"ok": True, "violations": violations}
    finally:
        c.close()


@ads_router.post("/slots/move")
def move_slot(body: MoveIn, user=Depends(require("producer"))):
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            slot = _get_slot(c, body.slot_id)
            if slot["status"] in ("playing", "played"):
                raise HTTPException(409, "已开播/已播广告段不能移动，事实不可改写")
            target = c.execute("SELECT id,label FROM ad_blocks WHERE id=?", (body.block_id,)).fetchone()
            if not target:
                raise HTTPException(404, f"目标广告块 {body.block_id} 不存在")
            old_block = slot["block_id"]
            same_block = old_block == body.block_id
            if same_block:
                others = [i for i in _ordered_ids(c, old_block) if i != body.slot_id]
                ordered = list(others)
                ordered.insert(_insert_index(body.position, len(ordered)), body.slot_id)
                c.execute("UPDATE ad_slots SET block_id=? WHERE id=?",
                          (body.block_id, body.slot_id))
                _renumber(c, old_block, ordered)
                v_old = _violations_for_block(c, old_block)
                v_new = v_old
            else:
                source_ids = [i for i in _ordered_ids(c, old_block) if i != body.slot_id]
                target_ids = _ordered_ids(c, body.block_id)
                target_ids.insert(_insert_index(body.position, len(target_ids)), body.slot_id)
                c.execute("UPDATE ad_slots SET block_id=? WHERE id=?",
                          (body.block_id, body.slot_id))
                _renumber(c, old_block, source_ids)
                _renumber(c, body.block_id, target_ids)
                v_old = _violations_for_block(c, old_block)
                v_new = _violations_for_block(c, body.block_id)
            log_event(c, now, user, "ad_slot_move",
                      f"将 {body.slot_id}「{slot['title']}」从 {old_block} 移到 {body.block_id}，"
                      "两个广告块均已重新检查相邻关系", body.slot_id,
                      json.dumps({"old_violations": v_old, "new_violations": v_new},
                                 ensure_ascii=False))
            return {"ok": True, "violations": {"old_block": v_old, "new_block": v_new}}
    finally:
        c.close()


@ads_router.post("/slots/{sid}/remove")
def remove_slot(sid: str, body: WithdrawIn, user=Depends(require("producer"))):
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            slot = _get_slot(c, sid)
            if slot["status"] in ("playing", "played"):
                raise HTTPException(409, "已开播/已播广告段不能直接移除")
            c.execute("UPDATE ad_slots SET status='removed',removal_reason=? WHERE id=?",
                      (body.reason or "编排移除", sid))
            violations = _violations_for_block(c, slot["block_id"])
            log_event(c, now, user, "ad_slot_remove",
                      f"移除广告段 {sid}「{slot['title']}」：{body.reason or '编排移除'}；"
                      "已重新检查所在块相邻关系", sid,
                      json.dumps({"violations": violations}, ensure_ascii=False))
            return {"ok": True, "violations": violations}
    finally:
        c.close()


@ads_router.post("/blocks/{bid}/insert-program")
def insert_program(bid: str, body: ProgramIn, user=Depends(require("producer"))):
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            b = c.execute("SELECT * FROM ad_blocks WHERE id=?", (bid,)).fetchone()
            if not b:
                raise HTTPException(404, "广告块不存在")
            sid = "A-P" + uuid.uuid4().hex[:6].upper()
            existing = _ordered_ids(c, bid)
            c.execute(
                "INSERT INTO ad_slots (id,block_id,position,kind,title,status,"
                "proposed_by,proposed_at_sec,created_at_sec) VALUES (?,?,?,?,?,?,?,?,?)",
                (sid, bid, 0, "program", body.title, "placed", user["id"], now, now))
            ordered = list(existing)
            ordered.insert(_insert_index(body.position, len(ordered)), sid)
            _renumber(c, bid, ordered)
            violations = _violations_for_block(c, bid)
            log_event(c, now, user, "ad_program_insert",
                      f"向 {b['label']} 补入节目段「{body.title}」，相邻关系已重新检查："
                      + ("存在冲突" if violations else "无同竞争类别相邻"), bid,
                      json.dumps({"violations": violations}, ensure_ascii=False))
            return {"ok": True, "slot_id": sid, "violations": violations}
    finally:
        c.close()


@ads_router.post("/blocks/{bid}/overrun-withdraw")
def overrun_withdraw(bid: str, body: WithdrawIn, user=Depends(require("producer"))):
    """节目超时吞掉广告块：撤下块内未播广告，保留缺口并生成补播协商待办。"""
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            b = c.execute("SELECT * FROM ad_blocks WHERE id=?", (bid,)).fetchone()
            if not b:
                raise HTTPException(404, "广告块不存在")
            slots = [dict(r) for r in c.execute(
                "SELECT * FROM ad_slots WHERE block_id=? AND kind='ad' AND status IN "
                "('proposed','placed') ORDER BY position", (bid,))]
            if not slots:
                raise HTTPException(409, f"{b['label']} 没有可因超时撤下的未播广告段")
            # 引用主任务最近的超时事件，把两条串联单事实连起来
            ovr = c.execute(
                "SELECT message FROM events WHERE type='overrun' ORDER BY id DESC LIMIT 1").fetchone()
            ovr_msg = ovr["message"] if ovr else "主节目拖时"
            withdrawn, makeups = [], []
            for s in slots:
                reason = (body.reason or
                          f"主节目超时（{ovr_msg}）导致 {b['label']} 窗口被吞，制片人撤下该广告；"
                          "计划次数不等于履约，权益缺口转入补播协商")
                c.execute("UPDATE ad_slots SET status='removed',removal_reason=? WHERE id=?",
                          (reason, s["id"]))
                withdrawn.append({"slot_id": s["id"], "title": s["title"],
                                 "contract_id": s["contract_id"], "entitlement_id": s["entitlement_id"]})
                ent = c.execute("SELECT status FROM ad_entitlements WHERE id=?",
                                 (s["entitlement_id"],)).fetchone()
                if ent and ent["status"] != "qualified":
                    existing = c.execute(
                        "SELECT id FROM ad_makeups WHERE entitlement_id=? AND status IN "
                        "('requested','scheduled')", (s["entitlement_id"],)).fetchone()
                    if not existing:
                        mkid = "MK-" + uuid.uuid4().hex[:8].upper()
                        c.execute(
                            "INSERT INTO ad_makeups (id,contract_id,entitlement_id,origin_slot_id,"
                            "reason,client_agreed,requested_by,requested_at_sec,status) "
                            "VALUES (?,?,?,?,?,0,?,?,'requested')",
                            (mkid, s["contract_id"], s["entitlement_id"], s["id"], reason,
                             user["id"], now))
                        makeups.append(mkid)
                        c.execute(
                            "INSERT INTO todos (text,segment_id,created_by,created_at_sec,status,auto) "
                            "VALUES (?,?,?,?,'open',1)",
                            (f"【广告履约】{s['id']}「{s['title']}」因节目超时撤下，"
                             f"合同 {s['contract_id']} 第 {s['fulfillment_no']} 次权益未履约，"
                             "保留错过原因并发起客户同意的补播协商（新时段、继承原权益）",
                             None, "sales-1", now))
            log_event(c, now, user, "ad_overrun_withdraw",
                      f"节目超时撤广告：{b['label']} 撤下 {len(withdrawn)} 条（"
                      + "、".join(w["slot_id"] for w in withdrawn) +
                      f"）；关联主任务超时：{ovr_msg}；生成补播协商 {len(makeups)} 条，"
                      "任何路线都不保证无条件按时播出", bid,
                      json.dumps({"withdrawn": withdrawn, "makeups": makeups}, ensure_ascii=False))
            return {"ok": True, "withdrawn": withdrawn, "makeup_ids": makeups,
                    "violations": _violations_for_block(c, bid)}
    finally:
        c.close()


# ------------------------------------------------------------ audition
@ads_router.post("/auditions/resolve")
def resolve_auditions(body: ResolveIn, user=Depends(require("director", "host"))):
    """临播准备：解析每条广告当前有效素材，绑定到试听工单（不缩短音频）。"""
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            q = ("SELECT a.*, s.id AS slot_id, s.title AS slot_title, s.contract_id,"
                 " s.status AS slot_status, s.kind FROM ad_auditions a "
                 "JOIN ad_slots s ON s.id=a.slot_id")
            params: list[Any] = []
            if body.slot_ids:
                q += " WHERE s.id IN (" + ",".join("?" * len(body.slot_ids)) + ")"
                params.extend(body.slot_ids)
            rows = c.execute(q, params).fetchall()
            resolved, blocked, already = [], [], []
            for r in rows:
                a = dict(r)
                if a["kind"] != "ad" or a["slot_status"] in ("removed",):
                    continue
                cur = resolve_material(c, a["contract_id"])
                if not cur:
                    blocked.append({"slot_id": a["slot_id"],
                                    "reason": "合同没有审看+客户签认+启用中的有效素材"})
                    continue
                if a["status"] == "done" and a["material_id"] == cur["id"]:
                    already.append(a["slot_id"])
                    continue
                if a["status"] in ("waiting", "redo", "open") or a["material_id"] is None:
                    c.execute(
                        "UPDATE ad_auditions SET material_id=?,status='open',"
                        "started_at_sec=COALESCE(started_at_sec,?),updated_at_sec=? WHERE id=?",
                        (cur["id"], now, now, a["id"]))
                    resolved.append({"slot_id": a["slot_id"], "material_id": cur["id"],
                                     "file_name": cur["file_name"], "redo": a["status"] == "redo"})
            log_event(c, now, user, "ad_audition_resolve",
                      f"临播解析最终素材：新绑定/重开试听 {len(resolved)} 条，"
                      f"已完成且一致 {len(already)} 条，无有效素材阻断 {len(blocked)} 条；"
                      "每条最终素材试听仍需 1 个可推进工作单位")
            return {"ok": True, "resolved": resolved, "already": already, "blocked": blocked}
    finally:
        c.close()


@ads_router.post("/auditions/{aid}/advance")
def advance_audition(aid: int, body: AdvanceIn, user=Depends(require("director", "host"))):
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            a = c.execute("SELECT * FROM ad_auditions WHERE id=?", (aid,)).fetchone()
            if not a:
                raise HTTPException(404, "试听工单不存在")
            a = dict(a)
            if not a["material_id"]:
                raise HTTPException(409, "尚未解析最终素材，请先执行临播解析")
            if a["status"] == "done":
                return {"ok": True, "audition": a, "completed": True, "note": "该试听已完成"}
            new_done = min(int(a["required_units"]), int(a["done_units"]) + body.units)
            completed = new_done >= int(a["required_units"])
            if completed:
                attempts = parse_json(a["attempts_json"], [])
                attempts.append({"material_id": a["material_id"], "units": int(a["required_units"]),
                                 "by": user["id"], "at_sec": now})
                c.execute(
                    "UPDATE ad_auditions SET done_units=?,status='done',auditor_id=?,"
                    "completed_at_sec=?,attempts_json=?,updated_at_sec=? WHERE id=?",
                    (new_done, user["id"], now, json.dumps(attempts, ensure_ascii=False), now, aid))
                slot = c.execute("SELECT title FROM ad_slots WHERE id=?", (a["slot_id"],)).fetchone()
                mat = c.execute("SELECT file_name FROM ad_materials WHERE id=?",
                                (a["material_id"],)).fetchone()
                log_event(c, now, user, "ad_audition_done",
                          f"{user['name']} 完成 {a['slot_id']}「{slot['title'] if slot else ''}」"
                          f"最终素材「{mat['file_name'] if mat else a['material_id']}」试听"
                          f"（推进 {body.units} 个工作单位，累计 {new_done}/{a['required_units']}）",
                          a["slot_id"])
            else:
                c.execute("UPDATE ad_auditions SET done_units=?,status='auditing',updated_at_sec=? "
                          "WHERE id=?", (new_done, now, aid))
            row = c.execute("SELECT * FROM ad_auditions WHERE id=?", (aid,)).fetchone()
            return {"ok": True, "completed": completed, "audition": dict(row)}
    finally:
        c.close()


@ads_router.post("/auditions/advance-all")
def advance_all_auditions(user=Depends(require("director", "host"))):
    """Advance every resolved-but-unfinished audition by one work unit."""
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            rows = c.execute(
                "SELECT * FROM ad_auditions WHERE status IN ('open','auditing','redo') "
                "AND material_id IS NOT NULL ORDER BY id").fetchall()
            advanced, completed = 0, 0
            for r in rows:
                a = dict(r)
                new_done = min(int(a["required_units"]), int(a["done_units"]) + 1)
                advanced += 1
                if new_done >= int(a["required_units"]):
                    attempts = parse_json(a["attempts_json"], [])
                    attempts.append({"material_id": a["material_id"],
                                     "units": int(a["required_units"]), "by": user["id"],
                                     "at_sec": now})
                    c.execute(
                        "UPDATE ad_auditions SET done_units=?,status='done',auditor_id=?,"
                        "completed_at_sec=COALESCE(completed_at_sec,?),attempts_json=?,"
                        "updated_at_sec=? WHERE id=?",
                        (new_done, user["id"], now,
                         json.dumps(attempts, ensure_ascii=False), now, a["id"]))
                    completed += 1
                else:
                    c.execute("UPDATE ad_auditions SET done_units=?,status='auditing',updated_at_sec=? "
                              "WHERE id=?", (new_done, now, a["id"]))
            log_event(c, now, user, "ad_audition_batch",
                      f"{user['name']} 批量推进最终试听 {advanced} 个工作单位，其中 {completed} 条完成；"
                      "每条对应 1 个单位，未缩短模拟音频")
            return {"ok": True, "advanced": advanced, "completed": completed}
    finally:
        c.close()


# ------------------------------------------------------------ playback
@ads_router.post("/playback/start")
def playback_start(body: PlayStartIn, user=Depends(require("director", "host"))):
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            playing = c.execute("SELECT id FROM ad_playbacks WHERE result='playing'").fetchone()
            if playing:
                raise HTTPException(409, "已有一条广告正在播出（任意时刻只有一个广告播放事实）")
            slot = _get_slot(c, body.slot_id)
            if slot["kind"] != "ad":
                raise HTTPException(409, "节目段不是广告履约，不能按广告开播")
            if slot["status"] == "playing":
                raise HTTPException(409, "该广告段正在播出")
            if slot["status"] in ("played", "removed"):
                raise HTTPException(409, f"广告段状态为 {slot['status']}，不能再次开播；"
                                          "补播须另占新时段并继承原权益")
            contract = _get_contract(c, slot["contract_id"])
            violations = _violations_for_block(c, slot["block_id"])
            mine = [v for v in violations if body.slot_id in v["slot_ids"]]
            if mine:
                raise HTTPException(409, "相邻竞争类别冲突未解除，不能开播：" + mine[0]["message"])
            resolved = resolve_material(c, contract["id"])
            if not resolved:
                raise HTTPException(409, "合同没有当前有效素材（审看通过 + 客户签认 + 启用），不能开播")
            aud = c.execute("SELECT * FROM ad_auditions WHERE slot_id=?", (body.slot_id,)).fetchone()
            if not aud or aud["status"] != "done" or aud["material_id"] != resolved["id"]:
                raise HTTPException(409,
                                    f"「{slot['title']}」最终素材尚未完成与当前素材一致的试听，"
                                    "主持/导播试听完成前不能准备完成/开播")
            if body.material_id:
                played = c.execute("SELECT * FROM ad_materials WHERE id=?",
                                    (body.material_id,)).fetchone()
                if not played:
                    raise HTTPException(404, "指定的播出素材不存在")
                played = dict(played)
            else:
                played = resolved
            windows = windows_of(contract)
            _ok, win = in_any_window(windows, now)
            cur = c.execute(
                "INSERT INTO ad_playbacks (slot_id,contract_id,entitlement_id,block_id,"
                "bound_material_id,played_material_id,played_material_hash,played_file_name,"
                "planned_duration_sec,actual_start_sec,actual_end_sec,played_sec,"
                "window_start_sec,window_end_sec,in_window,ratio,material_match,result,"
                "verify_status,rule_eligible,started_by,created_at_sec) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (slot["id"], contract["id"], slot["entitlement_id"], slot["block_id"],
                 resolved["id"], played["id"], played["content_hash"], played["file_name"],
                 int(contract["fixed_duration_sec"]), now, now, 0,
                 win["start"] if win else None, win["end"] if win else None,
                 1 if (_ok and win) else 0, 0.0,
                 1 if played["content_hash"] == resolved["content_hash"] else 0,
                 "playing", "none", 0, user["id"], now))
            pid = cur.lastrowid
            c.execute("UPDATE ad_slots SET status='playing' WHERE id=?", (body.slot_id,))
            log_event(c, now, user, "ad_play_start",
                      f"{user['name']} 开播 {slot['id']}「{slot['title']}」：引用合同 {contract['id']}、"
                      f"绑定最终素材 {resolved['file_name']}，实际喂播 {played['file_name']}"
                      f"（哈希 {played['content_hash'][:10]}…），开始 {fmt_hms(now)}",
                      slot["id"], json.dumps({"playback_id": pid}, ensure_ascii=False))
            return {"ok": True, "playback_id": pid, "actual_start_sec": now}
    finally:
        c.close()


@ads_router.post("/playback/{pid}/stop")
def playback_stop(pid: int, body: PlayStopIn, user=Depends(require("director", "host"))):
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            p = c.execute("SELECT * FROM ad_playbacks WHERE id=?", (pid,)).fetchone()
            if not p:
                raise HTTPException(404, "播出事实不存在")
            p = dict(p)
            if p["result"] != "playing":
                raise HTTPException(409, f"播出事实 #{pid} 已结束（{p['result']}）")
            slot = _get_slot(c, p["slot_id"])
            contract = _get_contract(c, p["contract_id"])
            rule = rule_of(contract)
            planned = int(p["planned_duration_sec"])
            played_sec = float(body.played_sec if body.played_sec is not None else planned)
            if played_sec < 0:
                raise HTTPException(422, "播放时长不能为负")
            start = float(p["actual_start_sec"])
            end = start + played_sec
            ratio = round(played_sec / planned, 4) if planned else 0.0
            bound = c.execute("SELECT * FROM ad_materials WHERE id=?",
                              (p["bound_material_id"],)).fetchone()
            played_mat = c.execute("SELECT * FROM ad_materials WHERE id=?",
                                   (p["played_material_id"],)).fetchone()
            bound_hash = bound["content_hash"] if bound else p["played_material_hash"]
            material_match = bool(played_mat and played_mat["content_hash"] == bound_hash)
            windows = windows_of(contract)
            window_ok, win = in_any_window(windows, start, end)
            min_ratio = float(rule.get("min_ratio", 1.0))
            require_window = bool(rule.get("require_window", True))
            rule_eligible = (
                material_match and ratio + 1e-9 >= min_ratio
                and (not require_window or window_ok)
            )
            full = played_sec + 1e-9 >= planned
            if not material_match:
                result = "wrong_material"
            elif not full:
                result = "interrupted"
            elif not window_ok:
                result = "window_mismatch"
            else:
                result = "complete"
            if result == "complete" and rule_eligible:
                verify_status = "auto_confirmed"
                c.execute("UPDATE ad_entitlements SET status='qualified' WHERE id=?",
                          (p["entitlement_id"],))
            else:
                verify_status = "pending"
                if p["entitlement_id"]:
                    c.execute("UPDATE ad_entitlements SET status='verifying' WHERE id=? "
                              "AND status='pending'", (p["entitlement_id"],))
            c.execute(
                "UPDATE ad_playbacks SET actual_end_sec=?,played_sec=?,ratio=?,"
                "window_start_sec=?,window_end_sec=?,in_window=?,material_match=?,"
                "result=?,verify_status=?,rule_eligible=?,stopped_by=?,note=? WHERE id=?",
                (end, played_sec, ratio, win["start"] if win else None, win["end"] if win else None,
                 1 if window_ok else 0, 1 if material_match else 0, result, verify_status,
                 1 if rule_eligible else 0, user["id"], body.note, pid))
            c.execute("UPDATE ad_slots SET status='played' WHERE id=?", (p["slot_id"],))
            labels = RESULT_LABEL
            if verify_status == "auto_confirmed":
                log_event(c, end, user, "ad_play_complete",
                          f"播出完成 #{pid} {slot['id']}：合同 {contract['id']} / 素材 "
                          f"{p['played_file_name']}（哈希 {p['played_material_hash'][:10]}…）/ "
                          f"实际 {fmt_hms(start)}–{fmt_hms(end)} / 完整 {played_sec:g}s（计划 {planned}s）"
                          f" → 按合同完整性规则确认合格履约，权益 {p['entitlement_id']} 计 1 次",
                          slot["id"])
            else:
                reason = {"interrupted": f"只播 {played_sec:g}/{planned}s（{ratio:.0%}）",
                          "wrong_material": f"实际喂播 {p['played_file_name']} 与开播绑定素材"
                                            f"（{bound['file_name'] if bound else p['bound_material_id']}）"
                                            "内容哈希不一致",
                          "window_mismatch": f"实际时段 {fmt_hms(start)}–{fmt_hms(end)} 不在合同可播窗口内"}[result]
                log_event(c, end, user, "ad_play_pending",
                          f"播出异常 #{pid} {slot['id']}：{labels[result]}——{reason}；"
                          "只生成待核，不直接计入承诺次数；核单员按合同完整性规则裁定"
                          f"（本合同规则 min_ratio={min_ratio}、要求窗口={require_window}，"
                          f"规则可确认={bool(rule_eligible)}）", slot["id"])
                c.execute(
                    "INSERT INTO todos (text,segment_id,created_by,created_at_sec,status,auto) "
                    "VALUES (?,?,?,?,'open',1)",
                    (f"【广告履约】播出待核 #{pid}：{slot['id']}「{slot['title']}」{labels[result]}"
                     f"（{reason}），核单员需依据合同 {contract['id']} 完整性规则确认或驳回",
                     None, "verify-1", end))
            row = c.execute("SELECT * FROM ad_playbacks WHERE id=?", (pid,)).fetchone()
            return {"ok": True, "playback": dict(row), "result": result,
                    "verify_status": verify_status, "rule_eligible": bool(rule_eligible)}
    finally:
        c.close()


# ------------------------------------------------------------ verification
@ads_router.post("/verifications/{pid}/decide")
def verify_decide(pid: int, body: VerifyIn, user=Depends(require("verifier"))):
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            p = c.execute("SELECT * FROM ad_playbacks WHERE id=?", (pid,)).fetchone()
            if not p:
                raise HTTPException(404, "播出事实不存在")
            p = dict(p)
            if p["verify_status"] != "pending":
                raise HTTPException(409, f"事实 #{pid} 当前状态为 {p['verify_status']}，无需裁定")
            contract = _get_contract(c, p["contract_id"])
            rule = rule_of(contract)
            if body.decision == "confirmed":
                if not p["rule_eligible"]:
                    raise HTTPException(
                        409,
                        f"按合同 {contract['id']} 允许的完整性规则（完整度≥{rule.get('min_ratio')}、"
                        f"要求窗口={rule.get('require_window')}、素材须与绑定一致），"
                        f"本次事实 #{pid} 不满足确认条件（结果 {p['result']}，完整度 {p['ratio']:.0%}，"
                        f"窗口={'符合' if p['in_window'] else '不符'}，素材一致={bool(p['material_match'])}）；"
                        "核单员不能把半播/错素材/窗口不符直接确认为合格")
                c.execute(
                    "UPDATE ad_playbacks SET verify_status='confirmed',verify_by=?,"
                    "verified_at_sec=?,verify_note=? WHERE id=?",
                    (user["id"], now, body.note or "核单员按合同完整性规则确认合格", pid))
                if p["entitlement_id"]:
                    c.execute("UPDATE ad_entitlements SET status='qualified' WHERE id=?",
                              (p["entitlement_id"],))
                log_event(c, now, user, "ad_verify_confirmed",
                          f"核单员 {user['name']} 确认事实 #{pid} 合格：{p['slot_id']} 引用合同 "
                          f"{contract['id']}、素材 {p['played_file_name']}、实际 "
                          f"{fmt_hms(p['actual_start_sec'])}–{fmt_hms(p['actual_end_sec'])}；"
                          f"权益 {p['entitlement_id']} 计 1 次合格履约（{int(contract['unit_value_yuan'])} 元）",
                          p["slot_id"])
                return {"ok": True, "decision": "confirmed"}
            c.execute(
                "UPDATE ad_playbacks SET verify_status='rejected',verify_by=?,"
                "verified_at_sec=?,verify_note=? WHERE id=?",
                (user["id"], now, body.note or "核单员判定不合格，不计入履约次数", pid))
            if p["entitlement_id"]:
                c.execute("UPDATE ad_entitlements SET status='failed' WHERE id=?",
                          (p["entitlement_id"],))
            unit = int(contract["unit_value_yuan"])
            log_event(c, now, user, "ad_verify_rejected",
                      f"核单员 {user['name']} 驳回事实 #{pid}：{p['slot_id']} 结果 {p['result']}，"
                      "不计入承诺次数；原失败事实保留，形成权益缺口 "
                      f"{unit} 元（1 次），需客户同意的补播协商", p["slot_id"])
            c.execute(
                "INSERT INTO todos (text,segment_id,created_by,created_at_sec,status,auto) "
                "VALUES (?,?,?,?,'open',1)",
                (f"【广告履约】合同 {contract['id']}（{contract['brand']}）第 "
                 f"{p['entitlement_id'].split('-E')[-1] if p['entitlement_id'] else '?'} 次权益"
                 f"核单不合格（事实 #{pid}），缺口 {unit} 元；销售需与客户协商补播，"
                 "补播另占新时段并继承该权益，原失败事实不删除", None, "sales-1", now))
            return {"ok": True, "decision": "rejected"}
    finally:
        c.close()


# ------------------------------------------------------------ makeups
@ads_router.post("/makeups")
def create_makeup(body: MakeupIn, user=Depends(require("sales", "producer"))):
    """Negotiate + schedule a client-agreed makeup spot in a new time block.

    The makeup slot references the *same* entitlement (inherited gap). A failed
    original slot stays as history; a second failed makeup still never accumulates
    into a success.
    """
    c = connect()
    try:
        with write_tx(c):
            now = ad_clock(c)
            contract = _get_contract(c, body.contract_id)
            block = c.execute("SELECT * FROM ad_blocks WHERE id=?", (body.block_id,)).fetchone()
            if not block:
                raise HTTPException(404, f"补播目标广告块 {body.block_id} 不存在")
            mk = None
            if body.makeup_id:
                mk = c.execute("SELECT * FROM ad_makeups WHERE id=?", (body.makeup_id,)).fetchone()
                if not mk:
                    raise HTTPException(404, "补播协商单不存在")
                mk = dict(mk)
                if mk["status"] == "scheduled" and mk["slot_id"]:
                    raise HTTPException(409, "该补播协商已排期，不能重复创建补播段")
                ent_id = mk["entitlement_id"]
                c.execute("UPDATE ad_makeups SET client_agreed=?,client_note=?,status='requested' "
                          "WHERE id=?", (1 if body.client_agreed else 0,
                                         body.client_note or body.reason, mk["id"]))
                mkid = mk["id"]
            else:
                if not body.client_agreed:
                    raise HTTPException(409, "补播必须记录客户同意（client_agreed=true）后才能排新时段")
                if not body.entitlement_id:
                    raise HTTPException(422, "补播必须指定继承的原未履约权益 entitlement_id")
                ent = c.execute("SELECT * FROM ad_entitlements WHERE id=?",
                                (body.entitlement_id,)).fetchone()
                if not ent:
                    raise HTTPException(404, "权益不存在")
                if ent["status"] == "qualified":
                    raise HTTPException(409, "该权益已合格履约，不需要补播")
                ent_id = body.entitlement_id
                mkid = "MK-" + uuid.uuid4().hex[:8].upper()
                c.execute(
                    "INSERT INTO ad_makeups (id,contract_id,entitlement_id,reason,client_agreed,"
                    "client_note,requested_by,requested_at_sec,status) VALUES (?,?,?,?,?,?,?,?,'requested')",
                    (mkid, body.contract_id, ent_id, body.reason, 1,
                     body.client_note or "客户同意补播", user["id"], now))
            if not body.client_agreed:
                raise HTTPException(409, "补播排期需要客户同意记录")
            ent = c.execute("SELECT * FROM ad_entitlements WHERE id=?", (ent_id,)).fetchone()
            if not ent:
                raise HTTPException(404, "继承权益不存在")
            active = c.execute(
                "SELECT id FROM ad_slots WHERE entitlement_id=? AND kind='ad' AND "
                "status IN ('proposed','placed','playing')", (ent_id,)).fetchone()
            if active:
                raise HTTPException(409, f"权益 {ent_id} 已有在排补播/广告段 {active['id']}，不能重复占用")
            sid = "A-MK" + uuid.uuid4().hex[:6].upper()
            pos = _next_position(c, body.block_id)
            title = (f"补播 {contract['brand']} · 继承第 {ent['no']} 次权益"
                     f"（原缺口补播，新时段）")
            c.execute(
                "INSERT INTO ad_slots (id,block_id,position,kind,title,contract_id,entitlement_id,"
                "fulfillment_no,status,proposed_by,proposed_at_sec,makeup_id,created_at_sec) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, body.block_id, pos, "ad", title, body.contract_id, ent_id, ent["no"],
                 "placed", user["id"], now, mkid, now))
            c.execute(
                "INSERT INTO ad_auditions (slot_id,material_id,required_units,done_units,"
                "status,attempts_json,updated_at_sec) VALUES (?,?,1,0,'waiting','[]',?)",
                (sid, None, now))
            c.execute(
                "UPDATE ad_makeups SET status='scheduled',block_id=?,slot_id=?,scheduled_at_sec=? "
                "WHERE id=?", (body.block_id, sid, block["scheduled_sec"], mkid))
            c.execute(
                "INSERT INTO todos (text,segment_id,created_by,created_at_sec,status,auto) "
                "VALUES (?,?,?,?,'open',1)",
                (f"【广告履约】补播段 {sid} 已排入 {block['label']}，继承 {ent_id} 缺口权益；"
                 "需解析当前有效素材并试听 1 单位后播出；补播若再中断仍不能累计为成功",
                 None, "dir-1", now))
            log_event(c, now, user, "ad_makeup_schedule",
                      f"客户同意的补播已排：{sid} → {block['label']}（名义 {fmt_hms(block['scheduled_sec'])}），"
                      f"继承合同 {body.contract_id} 第 {ent['no']} 次未履约权益 {ent_id}；"
                      "原失败事实保留不删除，补播再次中断仍计未履约", sid,
                      json.dumps({"makeup_id": mkid, "slot_id": sid, "entitlement_id": ent_id},
                                 ensure_ascii=False))
            return {"ok": True, "makeup_id": mkid, "slot_id": sid, "entitlement_id": ent_id}
    finally:
        c.close()


# ------------------------------------------------------------ audio
@ads_router.get("/audio/{mid}/tone.wav", include_in_schema=False)
def ads_audio(mid: str, user=Depends(current_user)):
    c = connect()
    try:
        m = c.execute("SELECT * FROM ad_materials WHERE id=?", (mid,)).fetchone()
        if not m:
            raise HTTPException(404, "素材不存在")
        m = dict(m)
        wav = material_wav(m)
    finally:
        c.close()
    from fastapi.responses import StreamingResponse

    return StreamingResponse(iter([wav]), media_type="audio/wav",
                             headers={"Cache-Control": "no-cache",
                                      "Content-Disposition": f'inline; filename="ad-{mid}.wav"'})
