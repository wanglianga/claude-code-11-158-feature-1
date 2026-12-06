import { useState } from "react";
import type { AdsRun, AdsState, AdPlayback } from "../../ads-types";
import { fmt } from "../../format";
import { AdAudio, Hash, Pill, ResultPill, secg, yuan } from "./ads-shared";

type Role = string;

export default function AdsVerify({ ads, run, role }: { ads: AdsState; run: AdsRun; role: Role }) {
  const canVerify = role === "verifier";
  const [noteDraft, setNoteDraft] = useState<Record<number, string>>({});
  const pending = ads.verifications;

  async function decide(p: AdPlayback, decision: "confirmed" | "rejected") {
    const note = noteDraft[p.id] || (decision === "confirmed" ? "核单员按合同完整性规则确认" : "核单员判定不合格，不计入次数");
    const r = await run(`/api/ads/verifications/${p.id}/decide`, { decision, note });
    if (r && decision === "confirmed") window.alert(`事实 #${p.id} 已确认合格，对应权益计 1 次履约。`);
  }

  return (
    <div className="ads-page">
      <section className="card verify-hero">
        <div className="card-head">
          <h2>客户核单 · 权益金额核对</h2>
          <Pill tone={pending.length ? "warn" : "ok"}>{pending.length} 条待核</Pill>
        </div>
        <div className="verify-money-row">
          <div className="money-card"><span>合同承诺总额（仅核对）</span><b>{yuan(ads.summary.money_earned_yuan + ads.summary.money_gap_yuan)}</b></div>
          <div className="money-card ok"><span>已合格履约价值</span><b>{yuan(ads.summary.money_earned_yuan)}</b></div>
          <div className="money-card warn"><span>未履约缺口价值</span><b>{yuan(ads.summary.money_gap_yuan)}</b></div>
        </div>
        <p className="muted small">
          核单依据是真实播出事实（引用合同、实际素材哈希、实际起止与完整播放结果），
          <b>不是串联单上的计划条数</b>。半播 / 窗口不符 / 错素材只生成待核；核单员只能按合同约定的完整性规则确认。
          本题只做权益金额核对与客户同意的补播，不接支付退款。
        </p>
        <div className="table-wrap">
          <table className="table compact">
            <thead><tr><th>合同</th><th>品牌/类别</th><th>合同额×次数</th><th>单价</th><th>合格</th><th>已履约</th><th>缺口</th><th>未履约</th></tr></thead>
            <tbody>
              {ads.contracts.filter((c) => c.accounting.purchased_count > 0).map((c) => (
                <tr key={c.id}>
                  <td><b>{c.id}</b></td>
                  <td>{c.brand}<div className="mini muted">{c.category}</div></td>
                  <td>{yuan(c.total_amount_yuan)} × {c.accounting.purchased_count}</td>
                  <td>{yuan(c.accounting.unit_value_yuan)}</td>
                  <td className="ok">{c.accounting.qualified_count}/{c.accounting.purchased_count}</td>
                  <td className="ok">{yuan(c.accounting.earned_yuan)}</td>
                  <td className={c.accounting.gap_count ? "bad" : ""}>{c.accounting.gap_count} 次</td>
                  <td className={c.accounting.gap_value_yuan ? "bad" : ""}>{yuan(c.accounting.gap_value_yuan)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="info-box mini">
          样例合同 <b>CT-02 恒信汽车：120 元购买 3 次、每次合格履约价值 40 元</b>；
          种子事实为两次完整合格 + 一次 15/30 中断待核 → 初始已履约 <b>80 元</b>、未履约 <b>40 元</b>。
          在下方裁定中断事实为不合格后，可到「销售合同与缺口」发起客户同意的补播；补播再中断仍不计成功。
        </div>
      </section>

      <section className="card">
        <div className="card-head">
          <h2>待核队列（{pending.length}）</h2>
          <span className="muted small">每条都可回放实际喂播素材的本地模拟音源</span>
        </div>
        {pending.length === 0 ? (
          <div className="empty">没有待核事实。所有播出异常均已裁定，或尚未产生播出。</div>
        ) : (
          <div className="verify-queue">
            {pending.map((p) => {
              const c = ads.contracts.find((x) => x.id === p.contract_id);
              const rule = c?.rule;
              return (
                <div key={p.id} className={`verify-card verdict-${p.result}`}>
                  <div className="card-head">
                    <div>
                      <b className="mono">事实 #{p.id}</b> · {p.slot_id} {p.slot_title}
                      <span className="kind">{p.category}</span>
                    </div>
                    <ResultPill result={p.result} verify={p.verify_status} />
                  </div>
                  <div className="verify-grid">
                    <div className="kv"><span>引用合同</span><b>{p.contract_id}（{p.brand}）</b></div>
                    <div className="kv"><span>继承权益</span><span className="mono">{p.entitlement_id ?? "—"}</span></div>
                    <div className="kv"><span>开播绑定素材</span><span className="mono mini">{p.bound_material_id}</span></div>
                    <div className="kv"><span>实际喂播素材</span><span>{p.played_file_name} <Hash value={p.played_material_hash} /></span></div>
                    <div className="kv"><span>实际起止</span><span>{fmt(p.actual_start_sec)} – {fmt(p.actual_end_sec)}</span></div>
                    <div className="kv"><span>播放 / 计划</span>
                      <span className={p.ratio < 1 ? "bad" : "ok"}>{secg(p.played_sec)}s / {p.planned_duration_sec}s（{Math.round(p.ratio * 100)}%）</span>
                    </div>
                    <div className="kv"><span>可播窗口</span>
                      <span>{p.window_start_sec != null ? `${fmt(p.window_start_sec)}–${fmt(p.window_end_sec)}` : "无匹配窗口"}
                        <Pill tone={p.in_window ? "ok" : "danger"}>{p.in_window ? "窗口内" : "窗口不符"}</Pill>
                      </span>
                    </div>
                    <div className="kv"><span>素材内容一致</span>
                      <Pill tone={p.material_match ? "ok" : "danger"}>{p.material_match ? "一致（哈希相同，改名不影响）" : "不一致（放错素材）"}</Pill>
                    </div>
                    <div className="kv"><span>合同完整性规则</span>
                      <span className="mini">完整度 ≥ {Math.round((rule?.min_ratio ?? 1) * 100)}%{rule?.require_window ? " 且在窗口内" : ""}
                        {" → "}<b className={p.rule_eligible ? "ok" : "bad"}>{p.rule_eligible ? "规则允许确认" : "规则不允许确认"}</b>
                      </span>
                    </div>
                    <div className="kv"><span>实际音源</span><AdAudio url={p.played_audio_url ?? ""} btn="回放实际素材" /></div>
                  </div>
                  {p.note && <div className="mini muted">备注：{p.note}</div>}
                  {canVerify && (
                    <div className="verify-actions row gap">
                      <input className="input grow" placeholder="核单意见（可选）"
                             value={noteDraft[p.id] ?? ""}
                             onChange={(e) => setNoteDraft((d) => ({ ...d, [p.id]: e.target.value }))} />
                      <button className="btn btn-primary" disabled={!p.rule_eligible}
                              title={p.rule_eligible ? "按合同完整性规则确认合格" : "该事实不满足合同完整性规则，不能确认"}
                              onClick={() => decide(p, "confirmed")}>
                        按规则确认合格
                      </button>
                      <button className="btn btn-danger" onClick={() => decide(p, "rejected")}>判定不合格（计缺口）</button>
                    </div>
                  )}
                  {!canVerify && <div className="mini muted">仅客户核单员（verify-token）可裁定；当前身份只读。</div>}
                </div>
              );
            })}
          </div>
        )}
      </section>

      <section className="card">
        <div className="card-head"><h2>全部播出事实与核单结论（不可改写）</h2>
          <span className="muted small">{ads.playbacks.length} 条；失败事实与补播尝试均保留</span></div>
        <div className="table-wrap">
          <table className="table compact">
            <thead><tr><th>#</th><th>广告段</th><th>合同/权益</th><th>结果</th><th>核单</th><th>实际起止</th><th>时长</th><th>素材</th><th>裁定人/意见</th></tr></thead>
            <tbody>
              {[...ads.playbacks].sort((a, b) => a.id - b.id).map((p) => (
                <tr key={p.id} className={p.verify_status === "pending" ? "row-next" : ""}>
                  <td className="mono">{p.id}</td>
                  <td><b className="mono">{p.slot_id}</b><div className="mini muted">{p.slot_title}</div></td>
                  <td className="mini">{p.contract_id}<div className="mono">{p.entitlement_id}</div></td>
                  <td><ResultPill result={p.result} verify={p.verify_status} /></td>
                  <td><Pill tone={p.verify_status === "pending" ? "warn" : p.verify_status === "rejected" ? "danger" : "ok"}>{p.verify_label}</Pill></td>
                  <td className="mini mono">{fmt(p.actual_start_sec)}<br />{fmt(p.actual_end_sec)}</td>
                  <td className={p.ratio < 1 && p.result !== "playing" ? "bad" : ""}>{secg(p.played_sec)}s/{p.planned_duration_sec}s</td>
                  <td className="mini">{p.played_file_name}<Hash value={p.played_material_hash} /></td>
                  <td className="mini muted">{p.verify_by ?? "—"}{p.verify_note ? <div>{p.verify_note}</div> : null}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <h2>补播谱系（新时段继承原权益，失败不删除）</h2>
        {ads.makeups.length === 0 ? <div className="empty">暂无补播。</div> : (
          <div className="makeup-board">
            {ads.makeups.map((m) => {
              const attempts = ads.playbacks.filter((p) => p.slot_id === m.slot_id);
              return (
                <div key={m.id} className={`makeup-card mk-${m.status}`}>
                  <div className="card-head"><b>{m.id}</b><Pill tone={m.status === "scheduled" ? "ok" : "warn"}>{m.status}</Pill></div>
                  <div className="kv"><span>继承</span><b className="mono">{m.entitlement_id}</b></div>
                  <div className="kv"><span>补播段 / 块</span><span>{m.slot_id ?? "—"} / {m.block_label ?? m.block_id}</span></div>
                  <div className="mini muted">{m.reason}</div>
                  <div className="makeup-attempts">
                    {attempts.length === 0 && <span className="mini muted">补播段尚未播出（试听/播出在导播试听页）</span>}
                    {attempts.map((p) => (
                      <div key={p.id} className="attempt-row">
                        <ResultPill result={p.result} verify={p.verify_status} />
                        <span className="mini">#{p.id} {secg(p.played_sec)}s · {p.verify_label}</span>
                      </div>
                    ))}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
