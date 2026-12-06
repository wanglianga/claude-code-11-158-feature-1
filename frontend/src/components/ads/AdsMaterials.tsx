import { useState } from "react";
import type { AdsRun, AdsState, AdMaterial } from "../../ads-types";
import { fmt } from "../../format";
import { AdAudio, Hash, Pill } from "./ads-shared";

type Role = string;

export default function AdsMaterials({ ads, run, role }: { ads: AdsState; run: AdsRun; role: Role }) {
  const canReview = role === "reviewer";
  const canClient = role === "reviewer" || role === "sales";
  const canEdit = role === "reviewer" || role === "producer" || role === "sales";
  const [contractId, setContractId] = useState(ads.contracts[0].id);
  const [version, setVersion] = useState("v3 待审");
  const [fileName, setFileName] = useState("");
  const [freq, setFreq] = useState(600);
  const [renameDraft, setRenameDraft] = useState<Record<string, string>>({});

  async function registerMaterial() {
    const fname = fileName.trim() || `${contractId}_${version.replace(/\s/g, "")}.wav`;
    const r = await run("/api/ads/materials/register", {
      contract_id: contractId, version_label: version, file_name: fname, freq,
    });
    if (r) {
      setFileName("");
      window.alert(`素材已登记（${(r as any).material_id}），内容哈希按实际模拟音源计算；请审看员签名。`);
    }
  }

  async function review(m: AdMaterial, approved: boolean) {
    const note = window.prompt(approved ? "审看意见（可留空）" : "驳回原因（必填建议）", approved ? "内容合规，同意使用" : "");
    if (note === null) return;
    await run(`/api/ads/materials/${m.id}/review`, { approved, note: note || undefined });
  }

  async function clientApprove(m: AdMaterial) {
    const signer = window.prompt("客户签认人 / 授权代表", m.client_signer ?? `${ads.contracts.find((c) => c.id === m.contract_id)?.client_name ?? "客户"} 授权代表`);
    if (signer === null) return;
    const r = await run(`/api/ads/materials/${m.id}/client-approve`, { signer, note: "客户批准新素材并停旧" });
    if (r && (r as any).redo_auditions?.length) {
      window.alert(`已切换当前有效素材并停旧；发现 ${(r as any).redo_auditions.length} 条已完成试听需重做，请到「导播试听」处理。`);
    }
  }

  async function rename(m: AdMaterial) {
    const next = (renameDraft[m.id] ?? "").trim();
    if (!next || next === m.file_name) return;
    await run(`/api/ads/materials/${m.id}/rename`, { file_name: next });
    setRenameDraft((d) => ({ ...d, [m.id]: "" }));
  }

  const byContract = ads.contracts.map((c) => ({
    c,
    mats: ads.materials.filter((m) => m.contract_id === c.id),
  })).filter((g) => g.mats.length > 0);

  return (
    <div className="ads-page">
      <section className="card">
        <div className="card-head">
          <h2>素材审看与客户签认</h2>
          <span className="muted small">
            素材审看员须确认具体内容合规 <b>及</b> 客户签认；合同签过不能跳过素材。
            内容身份按音源哈希，<b>同素材改文件名仍是同一素材</b>。
          </span>
        </div>
        <div className="info-box mini">
          演示主线：时钟切到 <b>11:00</b> → 对 <b>M-MILK-NEW（星辰 v2 新稿，审看签名已具备）</b>
          点“记录客户签认并启用、停旧”；随后到「导播试听」把时钟切到 11:55 解析并推进 12 个试听单位。
        </div>

        {(canReview || canEdit) && (
          <div className="register-form">
            <h3 className="mini-title">登记新到达素材（本地模拟音源，时长取合同固定整秒）</h3>
            <div className="row gap wrap">
              <select className="input" value={contractId} onChange={(e) => setContractId(e.target.value)}>
                {ads.contracts.map((c) => <option key={c.id} value={c.id}>{c.id} {c.brand}（{c.fixed_duration_sec}s）</option>)}
              </select>
              <input className="input" style={{ width: 150 }} value={version} onChange={(e) => setVersion(e.target.value)} placeholder="版本标签，如 v3" />
              <input className="input grow" value={fileName} onChange={(e) => setFileName(e.target.value)} placeholder="文件名（可留空自动生成）" />
              <input className="input num" type="number" value={freq} onChange={(e) => setFreq(Number(e.target.value))} title="模拟提示音频率，用于区分素材" />
              <button className="btn btn-primary" onClick={registerMaterial}>登记素材</button>
            </div>
          </div>
        )}
      </section>

      {byContract.map(({ c, mats }) => (
        <section className="card" key={c.id}>
          <div className="card-head">
            <h2>{c.id} · {c.brand} <span className="kind">{c.category}</span></h2>
            <span className="muted small">{c.client_name} · 固定 {c.fixed_duration_sec}s · {mats.length} 份素材</span>
          </div>
          <div className="material-list">
            {mats.map((m) => (
              <div key={m.id} className={`material-card life-${m.lifecycle} review-${m.review_status}`}>
                <div className="material-main">
                  <div className="material-title">
                    <b className="mono">{m.id}</b>
                    <span>{m.version_label}</span>
                    <span className="material-fname" title={m.file_name}>{m.file_name}</span>
                    {m.same_content_count > 1 && <Pill tone="warn">同内容 ×{m.same_content_count}（哈希相同）</Pill>}
                  </div>
                  <div className="material-meta mini">
                    <Hash value={m.content_hash} />
                    <span>时长 {m.duration_sec}s（不缩短）</span>
                    <span>频率 {m.freq}Hz</span>
                    <AdAudio url={m.audio_url} />
                  </div>
                  <div className="sign-row">
                    <span className={`sign-box ${m.review_status === "approved" ? "signed" : m.review_status === "rejected" ? "rejected" : "pending"}`}>
                      审看：{m.review_status === "approved" ? "已合规签名" : m.review_status === "rejected" ? "已驳回" : "待审看"}
                      {m.review_signature && <div className="mini">签名：{m.review_signature} · {fmt(m.reviewed_at_sec)}</div>}
                      {m.review_note && <div className="mini muted">意见：{m.review_note}</div>}
                    </span>
                    <span className={`sign-box ${m.client_status === "signed" ? "signed" : "pending"}`}>
                      客户签认：{m.client_status === "signed" ? `已签认（${m.client_signer}）` : "未签认"}
                      {m.client_signature && <div className="mini">{m.client_signature} · {fmt(m.client_signed_at_sec)}</div>}
                    </span>
                    <Pill tone={m.lifecycle === "active" ? "ok" : m.lifecycle === "stopped" ? "danger" : "muted"}>
                      {m.lifecycle === "active" ? "当前有效素材" : m.lifecycle === "stopped" ? "已停旧（保留）" : "候选"}
                    </Pill>
                  </div>
                </div>
                <div className="material-actions">
                  {canReview && m.review_status !== "approved" && (
                    <>
                      <button className="btn btn-primary btn-mini" onClick={() => review(m, true)}>审看通过并签名</button>
                      <button className="btn btn-danger btn-mini" onClick={() => review(m, false)}>驳回</button>
                    </>
                  )}
                  {canClient && m.review_status === "approved" && m.lifecycle !== "active" && (
                    <button className="btn btn-primary btn-mini" onClick={() => clientApprove(m)}>
                      记录客户签认 · 启用并停旧
                    </button>
                  )}
                  {canEdit && (
                    <span className="rename-row">
                      <input
                        className="input btn-mini-input"
                        placeholder="改文件名（内容哈希不变）"
                        value={renameDraft[m.id] ?? ""}
                        onChange={(e) => setRenameDraft((d) => ({ ...d, [m.id]: e.target.value }))}
                      />
                      <button className="btn btn-ghost btn-mini" onClick={() => rename(m)}>改名</button>
                    </span>
                  )}
                </div>
              </div>
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}
