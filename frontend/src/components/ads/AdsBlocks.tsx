import { useState } from "react";
import type { AdsRun, AdsState, AdBlock, AdSlot } from "../../ads-types";
import { fmt, mmss } from "../../format";
import { Hash, Pill, SLOT_STATUS_LABEL, slotStatusTone } from "./ads-shared";

type Role = string;

export default function AdsBlocks({ ads, run, role }: { ads: AdsState; run: AdsRun; role: Role }) {
  const canEdit = role === "producer";
  const canPropose = role === "sales" || role === "producer";
  const violations = ads.blocks.flatMap((b) => b.violations);

  return (
    <div className="ads-page">
      <section className={`card ${violations.length ? "conflict-banner" : ""}`}>
        <div className="card-head">
          <h2>广告块编排与相邻竞争类别检查</h2>
          {violations.length === 0
            ? <Pill tone="ok">全部广告块相邻关系合法</Pill>
            : <Pill tone="danger">{violations.length} 处同竞争类别相邻</Pill>}
        </div>
        <p className="muted small">
          同一广告块内相邻广告不得同竞争类别；编辑挪动顺序、跨块移动和补入节目都由后端重新检查。
          冲突未解除时，相关广告不能开播。每个广告段只对应一份合同的一次具体履约（权益唯一占用）。
        </p>
        {violations.map((v, i) => (
          <div key={i} className="conflict-row">⚠ {v.message}（{v.block_id}：{v.title_a} ↔ {v.title_b}）</div>
        ))}
        {canPropose && <NewSlotForm ads={ads} run={run} defaultBlock="B80" />}
      </section>

      {ads.blocks.map((b) => (
        <BlockCard key={b.id} block={b} ads={ads} run={run} canEdit={canEdit} />
      ))}
    </div>
  );
}

function NewSlotForm({ ads, run, defaultBlock }: { ads: AdsState; run: AdsRun; defaultBlock: string }) {
  const [blockId, setBlockId] = useState(defaultBlock);
  const [contractId, setContractId] = useState("CT-06");
  const [entNo, setEntNo] = useState("");
  const [title, setTitle] = useState("");
  const contract = ads.contracts.find((c) => c.id === contractId);
  const maxNo = contract?.accounting.purchased_count ?? 1;

  async function submit() {
    const r = await run("/api/ads/slots", {
      block_id: blockId, kind: "ad", contract_id: contractId,
      entitlement_no: entNo ? Number(entNo) : undefined,
      title: title || undefined,
    });
    if (r && (r as any).violations?.length) {
      window.alert("位置已提交，但该块出现相邻竞争类别冲突，请在下方调整顺序或补入节目。");
    }
  }

  return (
    <div className="new-slot-form">
      <h3 className="mini-title">销售提议位置 / 制片排入广告段（占用合同一次履约）</h3>
      <div className="row gap wrap">
        <select className="input" value={blockId} onChange={(e) => setBlockId(e.target.value)}>
          {ads.blocks.map((b) => <option key={b.id} value={b.id}>{b.id} {b.label}</option>)}
        </select>
        <select className="input" value={contractId} onChange={(e) => { setContractId(e.target.value); setEntNo(""); }}>
          {ads.contracts.map((c) => <option key={c.id} value={c.id}>{c.id} {c.brand}（{c.category}，购 {c.accounting.purchased_count}）</option>)}
        </select>
        <select className="input" value={entNo} onChange={(e) => setEntNo(e.target.value)}>
          <option value="">自动选下一次权益</option>
          {Array.from({ length: maxNo }, (_, i) => i + 1).map((n) => {
            const ent = contract?.accounting.entitlements.find((e) => e.no === n);
            return <option key={n} value={n}>第 {n} 次（{ent?.status ?? "pending"}）</option>;
          })}
        </select>
        <input className="input grow" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="段标题（可留空自动生成）" />
        <button className="btn btn-primary" onClick={submit}>提交位置</button>
      </div>
    </div>
  );
}

function BlockCard({ block, ads, run, canEdit }: { block: AdBlock; ads: AdsState; run: AdsRun; canEdit: boolean }) {
  const [programTitle, setProgramTitle] = useState("");
  const [moveTarget, setMoveTarget] = useState<Record<string, string>>({});
  const [showProgram, setShowProgram] = useState(false);
  const others = ads.blocks.filter((b) => b.id !== block.id);

  async function reorder(orderedIds: string[]) {
    await run("/api/ads/slots/reorder", { block_id: block.id, ordered_slot_ids: orderedIds });
  }

  function moveRow(index: number, delta: -1 | 1) {
    const ids = block.slots.map((s) => s.id);
    const j = index + delta;
    if (j < 0 || j >= ids.length) return;
    const next = [...ids];
    [next[index], next[j]] = [next[j], next[index]];
    reorder(next);
  }

  async function moveTo(s: AdSlot) {
    const target = moveTarget[s.id];
    if (!target) return;
    await run("/api/ads/slots/move", { slot_id: s.id, block_id: target });
  }

  async function remove(s: AdSlot) {
    const reason = window.prompt(`移除 ${s.id}「${s.title}」的原因（编辑留痕）`, "编排调整，移出本块");
    if (reason === null) return;
    await run(`/api/ads/slots/${s.id}/remove`, { reason });
  }

  async function insertProgram() {
    const t = programTitle.trim();
    if (!t) return;
    await run(`/api/ads/blocks/${block.id}/insert-program`, { title: t });
    setProgramTitle("");
    setShowProgram(false);
  }

  async function overrun() {
    if (!window.confirm(`模拟主节目超时吞掉 ${block.label}？块内未播广告将被撤下并生成补播协商。`)) return;
    await run(`/api/ads/blocks/${block.id}/overrun-withdraw`, {
      reason: "主节目超时，广告块窗口被吞（演示）",
    });
  }

  return (
    <section className={`card block-card ${block.violations.length ? "block-conflict" : ""}`}>
      <div className="card-head">
        <div>
          <h2>{block.label} <span className="mono muted mini">{block.id}</span></h2>
          <div className="mini muted">名义时刻 {fmt(block.scheduled_sec)} · {block.context}</div>
        </div>
        <div className="tags">
          {block.violations.length > 0
            ? <Pill tone="danger">邻接冲突 ×{block.violations.length}</Pill>
            : <Pill tone="ok">邻接合法</Pill>}
          {canEdit && (
            <>
              <button className="btn btn-ghost btn-mini" onClick={() => setShowProgram((v) => !v)}>＋补入节目</button>
              <button className="btn btn-danger btn-mini" onClick={overrun}>节目超时撤广告</button>
            </>
          )}
        </div>
      </div>

      {block.violations.map((v, i) => (
        <div key={i} className="conflict-row">⚠ {v.message}</div>
      ))}

      {showProgram && canEdit && (
        <div className="row gap program-insert">
          <input className="input grow" value={programTitle} onChange={(e) => setProgramTitle(e.target.value)}
                 placeholder="补入的节目段标题（如：路况播报 / 口播垫乐）" />
          <button className="btn btn-primary btn-mini" onClick={insertProgram}>插入并复检邻接</button>
        </div>
      )}

      <div className="slot-list">
        {block.slots.map((s, i) => (
          <SlotRow key={s.id} s={s} index={i} total={block.slots.length} canEdit={canEdit}
                   onUp={() => moveRow(i, -1)} onDown={() => moveRow(i, 1)}
                   onRemove={() => remove(s)}
                   moveSelect={
                     <span className="move-control">
                       <select className="input btn-mini-input" value={moveTarget[s.id] ?? ""}
                               onChange={(e) => setMoveTarget((d) => ({ ...d, [s.id]: e.target.value }))}>
                         <option value="">移到…</option>
                         {others.map((b) => <option key={b.id} value={b.id}>{b.id} {b.label}</option>)}
                       </select>
                       <button className="btn btn-ghost btn-mini" disabled={!moveTarget[s.id]} onClick={() => moveTo(s)}>移动</button>
                     </span>
                   } />
        ))}
        {block.slots.length === 0 && <div className="empty">空广告块，可在上方提交位置。</div>}
      </div>
    </section>
  );
}

function SlotRow({ s, index, total, canEdit, onUp, onDown, onRemove, moveSelect }: {
  s: AdSlot; index: number; total: number; canEdit: boolean;
  onUp: () => void; onDown: () => void; onRemove: () => void; moveSelect: React.ReactNode;
}) {
  if (s.kind === "program") {
    return (
      <div className="slot-row slot-program">
        <div className="slot-pos">{index + 1}</div>
        <div className="slot-main">
          <div className="slot-title"><span className="kind kind-节目">节目</span><b>{s.id}</b> {s.title}</div>
          <div className="mini muted">补入的节目段：插入后把两侧广告物理隔开，邻接关系已重新检查</div>
        </div>
        {canEdit && <OrderControls index={index} total={total} onUp={onUp} onDown={onDown} />}
      </div>
    );
  }
  const aud = s.audition;
  return (
    <div className={`slot-row slot-ad slot-status-${s.status}`}>
      <div className="slot-pos">{index + 1}</div>
      <div className="slot-main">
        <div className="slot-title">
          <span className={`kind cat-${s.category ?? "none"}`}>{s.category ?? "广告"}</span>
          <b className="mono">{s.id}</b> {s.title}
          <Pill tone={slotStatusTone(s.status)}>{SLOT_STATUS_LABEL[s.status]}</Pill>
          {s.makeup_id && <Pill tone="accent">补播 {s.makeup_id}</Pill>}
        </div>
        <div className="slot-meta">
          <span>合同 <b>{s.contract_id}</b> · 权益 <span className="mono">{s.entitlement_id}</span> · 第 {s.fulfillment_no} 次</span>
          <span>时长 {mmss(s.contract?.fixed_duration_sec ?? 0)}</span>
          {s.removal_reason && <span className="bad mini">撤因：{s.removal_reason}</span>}
        </div>
        <div className="slot-meta">
          <span>最终素材：
            {s.resolved_material ? (
              <>
                <b>{s.resolved_material.file_name}</b> <Hash value={s.resolved_material.content_hash} />
              </>
            ) : <span className="bad">无当前有效素材（审看/签认/启用缺失）</span>}
          </span>
        </div>
        <div className="slot-meta">
          <span>审看/签认：见素材页</span>
          <span>试听：
            <Pill tone={aud ? (aud.status === "done" ? "ok" : aud.status === "redo" ? "danger" : "warn") : "muted"}>
              {aud ? `${aud.status} ${aud.done_units}/${aud.required_units} 单位` : "无工单"}
            </Pill>
            {aud?.redo_count ? <span className="bad mini"> 重做 {aud.redo_count} 次</span> : null}
            {s.audition_material && s.audition_material.id !== s.resolved_material?.id && (
              <span className="bad mini"> 试听素材与最终素材不一致</span>
            )}
          </span>
          {s.prep_ready && <Pill tone="ok">准备完成</Pill>}
        </div>
      </div>
      {canEdit && s.status !== "played" && s.status !== "playing" && (
        <div className="slot-actions">
          <OrderControls index={index} total={total} onUp={onUp} onDown={onDown} />
          {moveSelect}
          <button className="btn btn-danger btn-mini" onClick={onRemove}>移除</button>
        </div>
      )}
    </div>
  );
}

function OrderControls({ index, total, onUp, onDown }: { index: number; total: number; onUp: () => void; onDown: () => void }) {
  return (
    <span className="order-controls">
      <button className="btn btn-ghost btn-mini" disabled={index === 0} onClick={onUp} title="上移">↑</button>
      <button className="btn btn-ghost btn-mini" disabled={index === total - 1} onClick={onDown} title="下移">↓</button>
    </span>
  );
}
