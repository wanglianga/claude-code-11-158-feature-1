import { useState } from "react";
import type { AdsRun, AdsState, AdContract } from "../../ads-types";
import { fmt } from "../../format";
import { Pill, yuan, windowText } from "./ads-shared";

type Role = string;

export default function AdsContracts({ ads, run, role }: { ads: AdsState; run: AdsRun; role: Role }) {
  const canSales = role === "sales" || role === "producer";
  const gaps = ads.contracts.filter((c) => c.accounting.gap_count > 0 || c.accounting.pending_verify_count > 0);

  return (
    <div className="ads-page">
      <section className="card">
        <div className="card-head">
          <h2>销售合同与权益缺口</h2>
          <span className="muted small">
            每份合同写明活动 / 客户品牌 / 竞争类别 / 有效日期 / 可播窗口 / 购买次数 / 固定整秒时长；
            金额只核对权益（单价 = 合同额 ÷ 购买次数），不接支付退款。
          </span>
        </div>
        <div className="contract-grid">
          {ads.contracts.map((c) => (
            <ContractCard key={c.id} c={c} />
          ))}
        </div>
      </section>

      <section className="card">
        <div className="card-head">
          <h2>缺口与补播协商</h2>
          <span className="muted small">
            补播另占一次新时段但继承原未履约权益；原失败事实不删除，补播再次中断仍不能累计成一次成功。
          </span>
        </div>
        {gaps.length === 0 ? (
          <div className="empty">当前没有权益缺口或待核合同。</div>
        ) : (
          <div className="table-wrap">
            <table className="table compact">
              <thead>
                <tr>
                  <th>合同</th><th>品牌 / 类别</th><th>购买</th><th>合格</th><th>待核</th>
                  <th>缺口</th><th>已履约</th><th>未履约</th><th>权益明细</th>
                </tr>
              </thead>
              <tbody>
                {gaps.map((c) => (
                  <tr key={c.id}>
                    <td><b>{c.id}</b><div className="mini muted">{c.campaign}</div></td>
                    <td>{c.brand}<div className="mini muted">{c.category}</div></td>
                    <td>{c.accounting.purchased_count} 次</td>
                    <td className="ok">{c.accounting.qualified_count}</td>
                    <td className={c.accounting.pending_verify_count ? "warn" : ""}>{c.accounting.pending_verify_count}</td>
                    <td className={c.accounting.gap_count ? "bad" : ""}>{c.accounting.gap_count} 次</td>
                    <td className="ok">{yuan(c.accounting.earned_yuan)}</td>
                    <td className="bad">{yuan(c.accounting.gap_value_yuan)}</td>
                    <td>
                      <span className="ent-pips">
                        {c.accounting.entitlements.map((e) => (
                          <span key={e.id} className={`ent-pip ent-${e.status}`} title={`第 ${e.no} 次：${e.status}`}>
                            {e.no}
                          </span>
                        ))}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {canSales && <MakeupPanel ads={ads} run={run} />}

      <section className="card">
        <h2>补播协商单（含超时撤广告自动生成的协商）</h2>
        {ads.makeups.length === 0 ? (
          <div className="empty">暂无补播协商单。核单驳回或节目超时撤广告后会在此生成。</div>
        ) : (
          <div className="makeup-board">
            {ads.makeups.map((m) => (
              <div key={m.id} className={`makeup-card mk-${m.status}`}>
                <div className="card-head">
                  <b>{m.id}</b>
                  <Pill tone={m.status === "scheduled" ? "ok" : m.status === "requested" ? "warn" : "muted"}>
                    {m.status === "requested" ? "待客户同意/排期" : m.status === "scheduled" ? "已排新时段" : m.status}
                  </Pill>
                </div>
                <div className="kv"><span>合同 / 品牌</span><b>{m.contract_id} · {m.brand}</b></div>
                <div className="kv"><span>继承权益</span><b className="mono">{m.entitlement_id}</b></div>
                <div className="kv"><span>原失败段</span><span>{m.origin_slot_id ?? "—"}</span></div>
                <div className="kv"><span>客户同意</span>
                  <span className={m.client_agreed ? "ok" : "bad"}>{m.client_agreed ? `已同意（${m.client_note ?? ""}）` : "未记录"}</span>
                </div>
                <div className="mini muted makeup-reason">原因：{m.reason}</div>
                {m.status === "scheduled" && (
                  <div className="info-box mini">
                    补播段 <b>{m.slot_id}</b> 已排入 {m.block_label}
                    {m.slot && <span>；试听状态：{m.slot.audition ? m.slot.audition.status : "—"}</span>}
                  </div>
                )}
                {m.status === "requested" && role === "sales" && (
                  <ScheduleRequested mk={m.id} contractId={m.contract_id} reason={m.reason} ads={ads} run={run} />
                )}
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}

function ContractCard({ c }: { c: AdContract }) {
  const a = c.accounting;
  const pct = a.purchased_count ? Math.round((a.qualified_count / a.purchased_count) * 100) : 0;
  return (
    <div className={`contract-card ${a.gap_count > 0 ? "has-gap" : ""}`}>
      <div className="card-head">
        <div>
          <div className="contract-id"><b>{c.id}</b> <span className="kind">{c.category}</span></div>
          <div className="contract-campaign">{c.campaign}</div>
        </div>
        <Pill tone={a.fully_fulfilled ? "ok" : a.gap_count > 0 ? "warn" : "muted"}>
          {a.fully_fulfilled ? "已履约完" : `缺口 ${a.gap_count} 次`}
        </Pill>
      </div>
      <div className="kv"><span>客户 / 品牌</span><b>{c.client_name} · {c.brand}</b></div>
      <div className="kv"><span>有效日期</span><span>{c.valid_date}</span></div>
      <div className="kv"><span>可播窗口</span><span className="mini">{windowText(c.windows)}</span></div>
      <div className="kv"><span>购买 / 固定时长</span><span>{a.purchased_count} 次 × {c.fixed_duration_sec}s（整秒）</span></div>
      <div className="kv"><span>合同额 / 单价</span><span>{yuan(c.total_amount_yuan)} / {yuan(a.unit_value_yuan)}·次</span></div>
      <div className="kv"><span>完整性规则</span>
        <span className="mini">完整度 ≥ {Math.round(c.rule.min_ratio * 100)}%{c.rule.require_window ? " 且须在窗口内" : ""}</span>
      </div>
      <div className="fulfill-bar">
        <div className="fulfill-fill" style={{ width: `${pct}%` }} />
        <span className="fulfill-text">{a.qualified_count}/{a.purchased_count} 次合格 · 已履约 {yuan(a.earned_yuan)} · 未履约 {yuan(a.gap_value_yuan)}</span>
      </div>
      <div className="ent-pips">
        {a.entitlements.map((e) => (
          <span key={e.id} className={`ent-pip ent-${e.status}`} title={`第 ${e.no} 次：${e.status}`}>
            {e.no}·{e.status === "qualified" ? "合格" : e.status === "failed" ? "失败" : e.status === "verifying" ? "待核" : "待播"}
          </span>
        ))}
      </div>
      <div className="mini muted">销售负责人：{c.sales_owner_name}（{c.sales_owner_id}）</div>
    </div>
  );
}

function MakeupPanel({ ads, run }: { ads: AdsState; run: AdsRun }) {
  const [contractId, setContractId] = useState(ads.contracts[1]?.id ?? "CT-02");
  const [entId, setEntId] = useState("");
  const [blockId, setBlockId] = useState("B50");
  const [reason, setReason] = useState("原履约中断/撤广告，客户同意在新时段补播，继承原未履约权益");
  const [agreed, setAgreed] = useState(true);
  const contract = ads.contracts.find((c) => c.id === contractId);
  const candidates = contract?.accounting.entitlements.filter((e) => e.status !== "qualified") ?? [];

  async function submit() {
    const entitlement = entId || candidates[0]?.id;
    if (!entitlement) return;
    await run("/api/ads/makeups", {
      contract_id: contractId, entitlement_id: entitlement, block_id: blockId,
      reason, client_agreed: agreed, client_note: "销售页登记客户同意",
    });
  }

  return (
    <section className="card">
      <h2>发起客户同意的补播协商（排到新时段）</h2>
      <div className="makeup-form">
        <label>合同
          <select className="input" value={contractId} onChange={(e) => { setContractId(e.target.value); setEntId(""); }}>
            {ads.contracts.map((c) => <option key={c.id} value={c.id}>{c.id} {c.brand}（缺口 {c.accounting.gap_count}）</option>)}
          </select>
        </label>
        <label>继承权益
          <select className="input" value={entId || candidates[0]?.id || ""} onChange={(e) => setEntId(e.target.value)}>
            {candidates.length === 0 && <option value="">无未合格权益</option>}
            {candidates.map((e) => <option key={e.id} value={e.id}>{e.id}（第 {e.no} 次 · {e.status}）</option>)}
          </select>
        </label>
        <label>新时段广告块
          <select className="input" value={blockId} onChange={(e) => setBlockId(e.target.value)}>
            {ads.blocks.filter((b) => ["B50", "B51", "B80"].includes(b.id) || b.id.startsWith("B8")).map((b) => (
              <option key={b.id} value={b.id}>{b.id} {b.label}（{fmt(b.scheduled_sec)}）</option>
            ))}
          </select>
        </label>
        <label className="makeup-reason-input">补播原因
          <input className="input" value={reason} onChange={(e) => setReason(e.target.value)} />
        </label>
        <label className="check-line">
          <input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
          已取得客户同意（签认/邮件）
        </label>
        <button className="btn btn-primary" onClick={submit} disabled={!agreed || candidates.length === 0}>
          登记补播并排入新时段
        </button>
      </div>
      <p className="mini muted">提示：也可在下方“补播协商单”中对超时撤广告自动生成的 requested 单直接排期。</p>
    </section>
  );
}

function ScheduleRequested({ mk, contractId, reason, ads, run }: {
  mk: string; contractId: string; reason: string; ads: AdsState; run: AdsRun;
}) {
  const [blockId, setBlockId] = useState("B50");
  return (
    <div className="schedule-requested row gap">
      <select className="input" value={blockId} onChange={(e) => setBlockId(e.target.value)}>
        {ads.blocks.filter((b) => ["B50", "B51", "B80"].includes(b.id) || b.id.startsWith("B8")).map((b) => (
          <option key={b.id} value={b.id}>{b.id} {b.label}</option>
        ))}
      </select>
      <button
        className="btn btn-primary btn-mini"
        onClick={() => run("/api/ads/makeups", {
          makeup_id: mk, contract_id: contractId, block_id: blockId,
          reason, client_agreed: true, client_note: "客户已同意补播",
        })}
      >
        客户已同意，排期
      </button>
    </div>
  );
}
