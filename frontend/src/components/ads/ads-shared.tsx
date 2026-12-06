import { useState } from "react";
import { storedToken } from "../../api";
import { fmt } from "../../format";
import type { AdAudition, AdSlot } from "../../ads-types";

export function Pill({ tone, children }: { tone: "ok" | "warn" | "danger" | "muted" | "live" | "accent"; children: React.ReactNode }) {
  return <span className={`pill ${tone}`}>{children}</span>;
}

export function Hash({ value, full }: { value: string; full?: boolean }) {
  if (!value) return <span className="muted">—</span>;
  return (
    <code className="hash" title={value}>
      {full ? value : `${value.slice(0, 10)}…`}
    </code>
  );
}

/** Local simulated WAV probe. The <audio> element cannot set X-Token, so pass token via query. */
export function AdAudio({ url, btn = "试听本地音源" }: { url: string; btn?: string }) {
  const [src, setSrc] = useState<string | null>(null);
  const token = storedToken() ?? "";
  return (
    <span className="ad-audio">
      <button
        type="button"
        className="btn btn-ghost btn-mini"
        onClick={() => setSrc(`${url}?token=${encodeURIComponent(token)}`)}
      >
        ▶ {btn}
      </button>
      {src && <audio src={src} controls preload="none" style={{ height: 30, maxWidth: 230 }} />}
    </span>
  );
}

export function ClockText({ sec }: { sec: number | null | undefined }) {
  return <span className="mono">{fmt(sec)}</span>;
}

export function yuan(v: number) {
  return `¥${v}`;
}

/** Compact whole-second rendering for playback durations (backend may store floats). */
export function secg(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return String(Math.round(Number(v)));
}

export function windowText(windows: { start: number; end: number }[]): string {
  return windows.map((w) => `${fmt(w.start).slice(0, 5)}–${fmt(w.end).slice(0, 5)}`).join("、");
}

export const AUDITION_LABEL: Record<AdAudition["status"], string> = {
  waiting: "待临播解析",
  open: "已解析·待推进",
  auditing: "试听中",
  done: "试听完成",
  redo: "旧试听作废·需重做",
};

export function auditionTone(a: AdAudition | null | undefined): "ok" | "warn" | "danger" | "muted" {
  if (!a) return "muted";
  if (a.status === "done") return "ok";
  if (a.status === "redo") return "danger";
  if (a.status === "auditing") return "warn";
  return "muted";
}

export const SLOT_STATUS_LABEL: Record<AdSlot["status"], string> = {
  proposed: "销售提议",
  placed: "已排入",
  playing: "播出中",
  played: "已播（有事实）",
  removed: "已移除/撤下",
};

export function slotStatusTone(s: AdSlot["status"]): "ok" | "warn" | "danger" | "muted" | "live" {
  switch (s) {
    case "playing":
      return "live";
    case "played":
      return "ok";
    case "removed":
      return "danger";
    case "proposed":
      return "warn";
    default:
      return "muted";
  }
}

export function ResultPill({ result, verify }: { result: string; verify: string }) {
  if (result === "playing") return <Pill tone="live">播出中</Pill>;
  if (verify === "pending") return <Pill tone="warn">待核</Pill>;
  if (verify === "rejected") return <Pill tone="danger">核单不合格</Pill>;
  if (verify === "confirmed" || verify === "auto_confirmed") return <Pill tone="ok">合格履约</Pill>;
  if (result === "complete") return <Pill tone="ok">完整播放</Pill>;
  return <Pill tone="danger">{result}</Pill>;
}
