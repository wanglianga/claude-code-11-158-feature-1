// 广告承诺与播出核单域类型（与 backend/app/ads.py 的状态载荷对齐）

export interface AdWindow {
  start: number;
  end: number;
}

export interface AdRule {
  min_ratio: number;
  require_window: boolean;
}

export interface AdEntitlement {
  id: string;
  contract_id: string;
  no: number;
  status: "pending" | "verifying" | "qualified" | "failed";
}

export interface AdAccounting {
  contract_id: string;
  purchased_count: number;
  unit_value_yuan: number;
  total_amount_yuan: number;
  qualified_count: number;
  verifying_count: number;
  failed_entitlement_count: number;
  pending_verify_count: number;
  gap_count: number;
  earned_yuan: number;
  gap_value_yuan: number;
  fully_fulfilled: boolean;
  entitlements: AdEntitlement[];
}

export interface AdContract {
  id: string;
  campaign: string;
  client_name: string;
  brand: string;
  category: string;
  valid_date: string;
  windows: AdWindow[];
  purchased_count: number;
  fixed_duration_sec: number;
  unit_value_yuan: number;
  total_amount_yuan: number;
  rule: AdRule;
  sales_owner_id: string;
  sales_owner_name: string;
  status: string;
  accounting: AdAccounting;
}

export type ReviewStatus = "pending" | "approved" | "rejected";
export type ClientStatus = "none" | "signed";
export type MaterialLifecycle = "candidate" | "active" | "stopped";

export interface AdMaterial {
  id: string;
  contract_id: string;
  version_label: string;
  file_name: string;
  content_hash: string;
  duration_sec: number;
  freq: number;
  review_status: ReviewStatus;
  reviewer_id: string | null;
  review_signature: string | null;
  reviewed_at_sec: number | null;
  review_note: string | null;
  client_status: ClientStatus;
  client_signer: string | null;
  client_signature: string | null;
  client_signed_at_sec: number | null;
  lifecycle: MaterialLifecycle;
  note: string | null;
  created_at_sec: number;
  same_content_count: number;
  audio_url: string;
  duration_label: string;
  review_signature_ok: boolean;
  client_signed_ok: boolean;
}

export type AuditionStatus = "waiting" | "open" | "auditing" | "done" | "redo";

export interface AdAudition {
  id: number;
  slot_id: string;
  material_id: string | null;
  required_units: number;
  done_units: number;
  status: AuditionStatus;
  redo_count: number;
  attempts_json: string;
  auditor_id: string | null;
  started_at_sec: number | null;
  completed_at_sec: number | null;
  updated_at_sec: number | null;
}

export type SlotStatus = "proposed" | "placed" | "playing" | "played" | "removed";

export interface AdSlot {
  id: string;
  block_id: string;
  position: number;
  kind: "ad" | "program";
  title: string;
  contract_id: string | null;
  entitlement_id: string | null;
  fulfillment_no: number | null;
  status: SlotStatus;
  proposed_by: string | null;
  proposed_at_sec: number | null;
  removal_reason: string | null;
  makeup_id: string | null;
  created_at_sec: number;
  category?: string | null;
  brand?: string | null;
  client_name?: string | null;
  contract?: {
    id: string;
    brand: string;
    category: string;
    client_name: string;
    fixed_duration_sec: number;
    unit_value_yuan: number;
  } | null;
  resolved_material?: {
    id: string;
    file_name: string;
    content_hash: string;
    version_label: string;
  } | null;
  audition?: AdAudition | null;
  audition_material?: { id: string; file_name: string; content_hash: string } | null;
  prep_ready?: boolean;
}

export interface AdViolation {
  block_id: string;
  slot_ids: string[];
  positions: number[];
  category: string;
  brand_a: string;
  brand_b: string;
  title_a: string;
  title_b: string;
  message: string;
}

export interface AdBlock {
  id: string;
  label: string;
  scheduled_sec: number;
  context: string;
  status: string;
  slots: AdSlot[];
  violations: AdViolation[];
  ad_count: number;
}

export type PlaybackResult =
  | "playing"
  | "complete"
  | "interrupted"
  | "wrong_material"
  | "window_mismatch";
export type VerifyStatus = "none" | "pending" | "auto_confirmed" | "confirmed" | "rejected";

export interface AdPlayback {
  id: number;
  slot_id: string;
  contract_id: string;
  entitlement_id: string | null;
  block_id: string;
  bound_material_id: string;
  played_material_id: string;
  played_material_hash: string;
  played_file_name: string;
  planned_duration_sec: number;
  actual_start_sec: number;
  actual_end_sec: number;
  played_sec: number;
  window_start_sec: number | null;
  window_end_sec: number | null;
  in_window: number;
  ratio: number;
  material_match: number;
  result: PlaybackResult;
  verify_status: VerifyStatus;
  rule_eligible: number;
  started_by: string | null;
  stopped_by: string | null;
  verify_by: string | null;
  verified_at_sec: number | null;
  verify_note: string | null;
  note: string | null;
  created_at_sec: number;
  slot_title?: string;
  brand?: string | null;
  category?: string | null;
  played_hash_short?: string;
  played_audio_url?: string;
  result_label?: string;
  verify_label?: string;
  actual_duration_sec?: number;
}

export type MakeupStatus = "requested" | "scheduled" | "completed" | "cancelled";

export interface AdMakeup {
  id: string;
  contract_id: string;
  entitlement_id: string | null;
  origin_slot_id: string | null;
  origin_playback_id: number | null;
  reason: string;
  client_agreed: number;
  client_note: string | null;
  requested_by: string | null;
  requested_at_sec: number;
  status: MakeupStatus;
  block_id: string | null;
  slot_id: string | null;
  scheduled_at_sec: number | null;
  brand?: string | null;
  slot?: AdSlot | null;
  block_label?: string;
}

export interface AdEvent {
  id: number;
  at_sec: number;
  actor_id: string | null;
  actor_name: string | null;
  type: string;
  segment_id: string | null;
  message: string;
  detail?: unknown;
}

export interface AdTodo {
  id: number;
  text: string;
  segment_id: string | null;
  created_by: string | null;
  creator_name: string | null;
  created_at_sec: number;
  status: "open" | "done";
  auto: number;
}

export interface WorkAccounting {
  protocol: string;
  slot_count: number;
  timeline: {
    order_at_sec: number;
    material_change_at_sec: number;
    final_audition_start_at_sec: number;
  };
  deferred: {
    required_units: number;
    done_units: number;
    remaining_units: number;
    completed_slots: number;
    resolved_slots: number;
    redo_units: number;
    total_work_units: number;
    note: string;
  };
  lock_reference: {
    early_audited_units: number;
    early_at_sec: number;
    redo_units_required: number;
    total_work_units: number;
    wasted_units: number;
    note: string;
  };
}

export interface AdsSummary {
  contract_count: number;
  block_count: number;
  slot_count: number;
  adjacency_violation_count: number;
  pending_verify_count: number;
  open_makeup_count: number;
  open_todo_count: number;
  audition_done_total: number;
  audition_total: number;
  money_earned_yuan: number;
  money_gap_yuan: number;
}

export interface AdsState {
  protocol: string;
  day_date: string;
  clock_sec: number;
  clock_text: string;
  binding_note: string;
  work_accounting: WorkAccounting;
  contracts: AdContract[];
  materials: AdMaterial[];
  blocks: AdBlock[];
  slots: AdSlot[];
  auditions: AdAudition[];
  playbacks: AdPlayback[];
  verifications: AdPlayback[];
  makeups: AdMakeup[];
  events: AdEvent[];
  todos: AdTodo[];
  summary: AdsSummary;
}

export type AdsRun = <T = any>(path: string, body?: unknown, method?: string) => Promise<T | null>;
