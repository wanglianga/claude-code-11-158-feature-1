import { useState } from "react";
import type { AppState } from "../../types";
import type { AdsRun, AdsState } from "../../ads-types";
import { fmt } from "../../format";
import AdsContracts from "./AdsContracts";
import AdsMaterials from "./AdsMaterials";
import AdsBlocks from "./AdsBlocks";
import AdsAudition from "./AdsAudition";
import AdsVerify from "./AdsVerify";

type AdPage = "contracts" | "materials" | "blocks" | "audition" | "verify";

const DEFAULT_PAGE: Record<string, AdPage> = {
  sales: "contracts",
  reviewer: "materials",
  producer: "blocks",
  director: "audition",
  host: "audition",
  verifier: "verify",
};

const PAGES: { key: AdPage; label: string; hint: string }[] = [
  { key: "contracts", label: "销售合同与缺口", hint: "合同权益 / 金额核对 / 补播协商" },
  { key: "materials", label: "素材审看", hint: "合规审看签名 / 客户签认 / 改名" },
  { key: "blocks", label: "广告块编排", hint: "位置提议 / 邻接复检 / 撤广告" },
  { key: "audition", label: "导播试听", hint: "临播解析 / 12 个工作单位 / 播出" },
  { key: "verify", label: "客户核单", hint: "待核裁定 / 完整性规则 / 补播 lineage" },
];

const CLOCK_PRESETS: { label: string; sec: number }[] = [
  { label: "10:00 排单", sec: 10 * 3600 },
  { label: "11:00 换稿", sec: 11 * 3600 },
  { label: "11:55 试听", sec: 11 * 3600 + 55 * 60 },
  { label: "12:40 补播", sec: 12 * 3600 + 40 * 60 },
  { label: "19:10 晚块", sec: 19 * 3600 + 10 * 60 },
  { label: "20:00 黄金", sec: 20 * 3600 },
];

export default function AdsDesk({ state, run }: { state: AppState; run: AdsRun }) {
  const ads: AdsState | undefined = state.ads;
  const [page, setPage] = useState<AdPage>(DEFAULT_PAGE[state.user.role] ?? "contracts");
  const [resetting, setResetting] = useState(false);

  if (!ads) {
    return <div className="empty">广告履约模块正在初始化…</div>;
  }

  const s = ads.summary;
  const badgeFor = (k: AdPage): number => {
    if (k === "verify") return s.pending_verify_count;
    if (k === "blocks") return s.adjacency_violation_count;
    if (k === "audition") return ads.work_accounting.deferred.remaining_units;
    if (k === "contracts") return s.open_makeup_count;
    if (k === "materials") return ads.materials.filter((m) => m.review_status === "pending").length;
    return 0;
  };

  async function setClock(sec: number) {
    await run("/api/ads/clock/set", { sec });
  }

  async function resetDemo() {
    if (!window.confirm("重置广告演示数据？将恢复到 2026-12-07 10:00 的初始快照（含 12 条排单与 CT-02 的 80/40 样例）。")) return;
    setResetting(true);
    await run("/api/ads/reset", {});
    setResetting(false);
  }

  return (
    <div className="ads-desk">
      <section className="ads-shell-hero card">
        <div className="card-head">
          <div>
            <h2>广告承诺与播出核单 · {ads.day_date}（主任务节目的次日）</h2>
            <p className="muted small ads-hero-note">{ads.binding_note}</p>
          </div>
          <div className="ads-clock-box">
            <div className="ads-clock-now">{ads.clock_text}</div>
            <div className="ads-clock-presets">
              {CLOCK_PRESETS.map((p) => (
                <button
                  key={p.sec}
                  className={`btn btn-mini ${ads.clock_sec === p.sec ? "btn-primary" : "btn-ghost"}`}
                  onClick={() => setClock(p.sec)}
                  title={`把广告演示时钟调到 ${p.label}`}
                >
                  {p.label}
                </button>
              ))}
              <button className="btn btn-mini btn-danger" disabled={resetting} onClick={resetDemo}>
                {resetting ? "重置中…" : "重置演示"}
              </button>
            </div>
          </div>
        </div>
        <div className="ads-stat-row">
          <div className="ads-stat"><span>合同</span><b>{s.contract_count}</b></div>
          <div className="ads-stat"><span>广告块 / 广告段</span><b>{s.block_count} / {s.slot_count}</b></div>
          <div className={`ads-stat ${s.adjacency_violation_count ? "bad" : ""}`}>
            <span>邻接冲突</span><b>{s.adjacency_violation_count}</b>
          </div>
          <div className={`ads-stat ${s.pending_verify_count ? "warn" : ""}`}>
            <span>待核事实</span><b>{s.pending_verify_count}</b>
          </div>
          <div className={`ads-stat ${s.open_makeup_count ? "warn" : ""}`}>
            <span>补播待办</span><b>{s.open_makeup_count}</b>
          </div>
          <div className="ads-stat ok"><span>已履约金额</span><b>¥{s.money_earned_yuan}</b></div>
          <div className={`ads-stat ${s.money_gap_yuan ? "warn" : ""}`}>
            <span>权益缺口金额</span><b>¥{s.money_gap_yuan}</b>
          </div>
        </div>
      </section>

      <nav className="ads-subnav">
        {PAGES.map((p) => {
          const n = badgeFor(p.key);
          return (
            <button
              key={p.key}
              className={`ads-tab ${page === p.key ? "active" : ""}`}
              onClick={() => setPage(p.key)}
            >
              <span className="ads-tab-label">{p.label}</span>
              <span className="ads-tab-hint">{p.hint}</span>
              {n > 0 && <span className={`badge ${p.key === "blocks" || p.key === "verify" ? "warn" : ""}`}>{n}</span>}
            </button>
          );
        })}
      </nav>

      {page === "contracts" && <AdsContracts ads={ads} run={run} role={state.user.role} />}
      {page === "materials" && <AdsMaterials ads={ads} run={run} role={state.user.role} />}
      {page === "blocks" && <AdsBlocks ads={ads} run={run} role={state.user.role} />}
      {page === "audition" && <AdsAudition ads={ads} run={run} role={state.user.role} />}
      {page === "verify" && <AdsVerify ads={ads} run={run} role={state.user.role} />}

      <section className="card">
        <div className="card-head">
          <h2>广告域动态（与主任务事件流同库，含超时撤广告关联）</h2>
          <span className="muted small">最近 {ads.events.length} 条</span>
        </div>
        <div className="feed ads-feed">
          {[...ads.events].reverse().map((e) => (
            <div key={e.id} className={`feed-item t-${e.type}`}>
              <div className="feed-time">{fmt(e.at_sec)}</div>
              <div className="feed-body">
                <span className="feed-actor">{e.actor_name ?? "系统"}</span>
                <span className="feed-msg">{e.message}</span>
              </div>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
