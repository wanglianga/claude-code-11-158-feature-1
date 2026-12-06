import { useMemo, useState } from "react";
import type { AdsRun, AdsState, AdSlot } from "../../ads-types";
import { fmt, mmss } from "../../format";
import { AdAudio, AUDITION_LABEL, Hash, Pill, auditionTone } from "./ads-shared";

type Role = string;
const MAIN_IDS = new Set(Array.from({ length: 12 }, (_, i) => `A${String(i + 1).padStart(2, "0")}`));

export default function AdsAudition({ ads, run, role }: { ads: AdsState; run: AdsRun; role: Role }) {
  const canOperate = role === "director" || role === "host";
  const wa = ads.work_accounting;
  const d = wa.deferred;
  const mainSlots = useMemo(
    () => ads.slots.filter((s) => MAIN_IDS.has(s.id)).sort((a, b) => a.id.localeCompare(b.id)),
    [ads.slots],
  );
  const otherAuditions = ads.auditions.filter((a) => !MAIN_IDS.has(a.slot_id));
  const slotById = useMemo(() => new Map(ads.slots.map((s) => [s.id, s])), [ads.slots]);
  const matById = useMemo(() => new Map(ads.materials.map((m) => [m.id, m])), [ads.materials]);
  const playing = ads.playbacks.find((p) => p.result === "playing") ?? null;

  const switchStep = ads.materials.find((m) => m.id === "M-MILK-NEW");
  const stepChangeDone = switchStep?.client_status === "signed";
  const stepAuditionDone = d.completed_slots >= 12;

  async function resolveAll() {
    await run("/api/ads/auditions/resolve", {});
  }
  async function advanceAll() {
    const r = await run("/api/ads/auditions/advance-all", {});
    if (r) window.alert(`已推进 ${(r as any).advanced} 个试听工作单位，完成 ${(r as any).completed} 条。`);
  }
  async function advanceOne(auditionId: number) {
    await run(`/api/ads/auditions/${auditionId}/advance`, { units: 1 });
  }

  return (
    <div className="ads-page">
      <section className="card work-hero">
        <div className="card-head">
          <h2>绑定协议与试听工作量（本题选定：临播绑定）</h2>
          <Pill tone="accent">Protocol B · deferred</Pill>
        </div>
        <div className="timeline-steps">
          <TimelineStep time="10:00" title="排单完成 · 旧素材已合格"
            state="done" detail="12 条分处 B01–B12；制单只锁合同权益与候选集合，不锁素材、不产生试听" />
          <TimelineStep time="11:00" title="客户批准新稿并停旧"
            state={stepChangeDone ? "done" : "todo"}
            detail="新旧两份均带审看签名；新稿客户签认后成为当前有效素材，旧稿 stopped 保留" />
          <TimelineStep time="11:55" title="临播解析最终素材 · 开始试听"
            state={stepAuditionDone ? "done" : d.resolved_slots > 0 ? "active" : "todo"}
            detail="每条最终素材试听需 1 个可推进工作单位；等待发生在临播岗位，不用缩短音频掩盖" />
        </div>
        <div className="work-compare">
          <div className="work-col work-adopted">
            <h3>✅ 采用路线：临播绑定（实际工单）</h3>
            <div className="work-big"><b>{d.done_units}</b> / {d.required_units} 工作单位已完成</div>
            <div className="progress"><div className="progress-fill ok" style={{ width: `${(d.done_units / d.required_units) * 100}%` }} /></div>
            <div className="kv"><span>已完成条数</span><b>{d.completed_slots}/12</b></div>
            <div className="kv"><span>尚需试听工作</span><b className={d.remaining_units ? "warn" : "ok"}>{d.remaining_units} 单位</b></div>
            <div className="kv"><span>晚改触发重做</span><b>{d.redo_units} 单位</b></div>
            <p className="mini muted">{d.note}</p>
            {canOperate && (
              <div className="row gap">
                <button className="btn btn-primary" onClick={resolveAll}>① 解析最终素材</button>
                <button className="btn" onClick={advanceAll}>② 全部推进 1 单位</button>
              </div>
            )}
          </div>
          <div className="work-col work-lock">
            <h3>🔁 对照路线：制单绑定（仅测算，不建第二套播单）</h3>
            <div className="work-big"><b>{wa.lock_reference.total_work_units}</b> 单位（其中 {wa.lock_reference.wasted_units} 单位作废）</div>
            <div className="progress"><div className="progress-fill bad" style={{ width: "100%" }} /></div>
            <div className="kv"><span>10:00 已试听旧素材</span><b>{wa.lock_reference.early_audited_units} 单位</b></div>
            <div className="kv"><span>11:00 换稿后重做</span><b className="bad">{wa.lock_reference.redo_units_required} 单位</b></div>
            <p className="mini muted">{wa.lock_reference.note}</p>
          </div>
        </div>
      </section>

      <section className="card">
        <div className="card-head">
          <h2>星辰乳业 CT-01 · 12 条次日广告最终试听（每条 1 单位）</h2>
          <span className="muted small">最终素材 = 审看通过 + 客户签认 + 当前启用；试听完成须与解析素材一致</span>
        </div>
        <div className="table-wrap">
          <table className="table compact audition-table">
            <thead>
              <tr><th>广告段/块</th><th>最终素材（实际音源）</th><th>审看/签认</th><th>试听工单</th><th>工作单位</th>{canOperate && <th>操作</th>}</tr>
            </thead>
            <tbody>
              {mainSlots.map((s) => {
                const aud = s.audition;
                const mat = s.resolved_material ? matById.get(s.resolved_material.id) : undefined;
                const signOk = mat?.review_status === "approved" && mat?.client_status === "signed";
                return (
                  <tr key={s.id} className={aud?.status === "redo" ? "row-redo" : ""}>
                    <td><b className="mono">{s.id}</b><div className="mini muted">{s.block_id} · 第 {s.fulfillment_no} 次</div></td>
                    <td>
                      {mat ? (
                        <>
                          <div><b>{mat.file_name}</b> <Hash value={mat.content_hash} /></div>
                          <div className="mini muted">时长 {mat.duration_sec}s（合同固定整秒）</div>
                          <AdAudio url={mat.audio_url} btn="试听最终素材" />
                        </>
                      ) : <span className="bad">尚未解析出有效素材</span>}
                    </td>
                    <td>
                      {mat ? (
                        <>
                          <Pill tone={mat.review_status === "approved" ? "ok" : "danger"}>审看{mat.review_status === "approved" ? "已签名" : mat.review_status}</Pill>
                          <div className="mini" />
                          <Pill tone={mat.client_status === "signed" ? "ok" : "warn"}>客户{mat.client_status === "signed" ? "已签认" : "未签认"}</Pill>
                          <div className="mini muted">{signOk ? "合规与签认齐备" : "缺签认/审看"}</div>
                        </>
                      ) : "—"}
                    </td>
                    <td><Pill tone={auditionTone(aud)}>{AUDITION_LABEL[aud?.status ?? "waiting"]}</Pill>
                      {aud?.redo_count ? <div className="mini bad">已重做 {aud.redo_count} 次</div> : null}
                    </td>
                    <td className="mono">{aud ? `${aud.done_units}/${aud.required_units}` : "—"}</td>
                    {canOperate && (
                      <td>
                        {aud && aud.status !== "done" && aud.material_id ? (
                          <button className="btn btn-primary btn-mini" onClick={() => advanceOne(aud.id)}>推进试听 +1</button>
                        ) : aud?.status === "done" ? (
                          <Pill tone="ok">✓ 已完成</Pill>
                        ) : (
                          <span className="mini muted">先点“解析最终素材”</span>
                        )}
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <div className="card-head">
          <h2>其他广告段试听工单（含晚改重做、补播段）</h2>
          <span className="muted small">素材晚改后，已完成的试听会被自动找出并置为 redo</span>
        </div>
        <div className="table-wrap">
          <table className="table compact">
            <thead><tr><th>工单</th><th>广告段</th><th>绑定素材</th><th>状态</th><th>单位</th>{canOperate && <th>推进</th>}</tr></thead>
            <tbody>
              {otherAuditions.map((a) => {
                const s = slotById.get(a.slot_id);
                const mat = a.material_id ? matById.get(a.material_id) : undefined;
                return (
                  <tr key={a.id} className={a.status === "redo" ? "row-redo" : ""}>
                    <td className="mono">#{a.id}</td>
                    <td><b className="mono">{a.slot_id}</b><div className="mini muted">{s?.title ?? ""}</div></td>
                    <td>{mat ? <><b>{mat.file_name}</b> <Hash value={mat.content_hash} /></> : <span className="muted">未解析</span>}</td>
                    <td><Pill tone={auditionTone(a)}>{AUDITION_LABEL[a.status]}</Pill>{a.redo_count ? <div className="mini bad">重做 ×{a.redo_count}</div> : null}</td>
                    <td className="mono">{a.done_units}/{a.required_units}</td>
                    {canOperate && <td>
                      {a.status !== "done" && a.material_id ? (
                        <button className="btn btn-primary btn-mini" onClick={() => advanceOne(a.id)}>+1</button>
                      ) : a.status === "done" ? <Pill tone="ok">完成</Pill> : <span className="mini muted">等待解析</span>}
                    </td>}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      <PlaybackConsole ads={ads} run={run} canOperate={canOperate} playing={playing} />
    </div>
  );
}

function TimelineStep({ time, title, detail, state }: { time: string; title: string; detail: string; state: "done" | "active" | "todo" }) {
  return (
    <div className={`timeline-step tl-${state}`}>
      <div className="tl-time">{time}</div>
      <div className="tl-dot">{state === "done" ? "✓" : state === "active" ? "…" : ""}</div>
      <div className="tl-body">
        <b>{title}</b>
        <div className="mini muted">{detail}</div>
      </div>
    </div>
  );
}

function PlaybackConsole({ ads, run, canOperate, playing }: {
  ads: AdsState; run: AdsRun; canOperate: boolean; playing: AdsState["playbacks"][number] | null;
}) {
  const playable = ads.slots.filter((s) => s.kind === "ad" && (s.status === "placed" || s.status === "proposed"));
  const [slotId, setSlotId] = useState(playable[0]?.id ?? "");
  const [materialId, setMaterialId] = useState("");
  const [playedSec, setPlayedSec] = useState("");
  const [note, setNote] = useState("");
  const [last, setLast] = useState<any>(null);
  const slot: AdSlot | undefined = ads.slots.find((s) => s.id === slotId);
  const contract = slot?.contract;

  async function start() {
    const r = await run("/api/ads/playback/start", { slot_id: slotId, material_id: materialId || undefined });
    if (r) setLast(null);
  }
  async function stop() {
    const r = await run(`/api/ads/playback/${playing!.id}/stop`, {
      played_sec: playedSec === "" ? undefined : Number(playedSec),
      note: note || undefined,
    });
    if (r) {
      setLast(r);
      setNote("");
      setPlayedSec("");
    }
  }

  return (
    <section className="card playback-console">
      <div className="card-head">
        <h2>广告播出模拟（真正开播写合同 / 素材 / 实际起止 / 完整结果）</h2>
        {playing ? <Pill tone="live">● {playing.slot_id} 播出中</Pill> : <Pill tone="muted">无在播广告</Pill>}
      </div>
      <p className="muted small">
        开播门禁：邻接合法 + 当前有效素材（审看/客户签认/启用）+ 该素材的试听已完成。
        可故意选择已停旧素材制造“放错素材”；结束时填实际播放秒数可制造半播；把时钟调到窗口外可制造窗口不符。
      </p>

      {playing && (
        <div className="playing-box">
          <div className="kv"><span>播出事实 #{playing.id}</span><b>{playing.slot_id} {playing.slot_title}</b></div>
          <div className="kv"><span>合同 / 绑定素材</span><span>{playing.contract_id} / {playing.bound_material_id}</span></div>
          <div className="kv"><span>实际喂播</span><span>{playing.played_file_name} <Hash value={playing.played_material_hash} /></span></div>
          <div className="kv"><span>实际开始（广告时钟）</span><b>{fmt(playing.actual_start_sec)}</b></div>
          {canOperate && (
            <div className="row gap wrap stop-form">
              <label className="mini">实际播放秒数（留空=完整 {playing.planned_duration_sec}s）
                <input className="input num" type="number" min={0} value={playedSec} onChange={(e) => setPlayedSec(e.target.value)} placeholder={String(playing.planned_duration_sec)} />
              </label>
              <input className="input grow" value={note} onChange={(e) => setNote(e.target.value)} placeholder="播出备注（中断/异常原因）" />
              <button className="btn btn-danger" onClick={stop}>结束并生成播放结果</button>
            </div>
          )}
        </div>
      )}

      {!playing && canOperate && (
        <div className="row gap wrap start-form">
          <label className="mini">广告段
            <select className="input" value={slotId} onChange={(e) => setSlotId(e.target.value)}>
              {playable.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.id} · {s.title} {s.prep_ready ? "（准备完成）" : `（${s.audition?.status ?? "无试听"}）`}
                </option>
              ))}
            </select>
          </label>
          <label className="mini">实际播出素材（默认=当前最终素材；可改选制造错素材）
            <select className="input" value={materialId} onChange={(e) => setMaterialId(e.target.value)}>
              <option value="">默认：{slot?.resolved_material?.file_name ?? "当前有效素材"}</option>
              {ads.materials.map((m) => (
                <option key={m.id} value={m.id}>{m.id} {m.file_name}（{m.lifecycle}/{m.review_status}/{m.client_status}）</option>
              ))}
            </select>
          </label>
          <button className="btn btn-primary big" onClick={start} disabled={!slotId}>开始播出</button>
        </div>
      )}

      {last && (
        <div className={`verdict-box verdict-${last.result}`}>
          <b>播放结果：{last.playback?.result_label ?? last.result}</b>
          <span>核单状态：{last.playback?.verify_label ?? last.verify_status}</span>
          <span>合同规则可确认：{last.rule_eligible ? "是" : "否"}</span>
          {last.result !== "complete" && <div className="mini">异常事实已进入「客户核单」待核队列；系统不会把计划条数相加。</div>}
        </div>
      )}

      <div className="mini muted">提示：用顶部时钟预设把广告演示时钟调到对应时刻（如 21:00 制造窗口外）；模拟 WAV 为合同固定时长，试听工作量靠逐条推进体现，不以缩短音频掩盖。</div>
    </section>
  );
}
