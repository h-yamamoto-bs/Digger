import { create } from "zustand";
import { ApiError, call, jobRunningText } from "./api/client";
import type { GroupSummary, InventorySummary, JobState, PlanBrief, PlanNode, SessionState } from "./api/types";

export type Stage = "home" | "survey" | "groups" | "plans" | "execute" | "output";

/** この調査を開いている間だけ。場所やファイル名は端末の設定には保存しない。 */
export interface FolderSelection {
  planId: number;
  updatedAt: string;
  folders: PlanNode[];
}

export function samePlan(selection: FolderSelection, plan: PlanBrief | undefined) {
  return plan?.id === selection.planId && plan.updated_at === selection.updatedAt && !plan.stale;
}

interface AppStore {
  folderSelection: FolderSelection | null;
  setFolderSelection: (next: FolderSelection | null) => void;
  session: SessionState | null;
  stage: Stage;
  inventory: InventorySummary | null;
  groupSummary: GroupSummary | null;
  /** 台帳が変わったら増やす。各画面はこれを見て読み直す。 */
  version: number;
  job: JobState | null;
  /** 確認できなかった件数の内訳を開く */
  unverifiedOpen: boolean;
  /** まとまり画面のタブ（帯から未分類・未解析へ飛ぶため） */
  groupsTab: string;
  setGroupsTab: (t: string) => void;
  setStage: (s: Stage) => void;
  setUnverifiedOpen: (v: boolean) => void;
  refresh: () => Promise<void>;
  bump: () => void;
  runJob: (kind: string, params?: Record<string, unknown>) => Promise<JobState>;
  resumeJob: (job: JobState) => Promise<JobState>;
  cancelJob: () => Promise<void>;
  closeSession: () => void;
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export const useApp = create<AppStore>((set, get) => ({
  folderSelection: null,
  setFolderSelection: (folderSelection) => set({ folderSelection }),
  session: null,
  stage: "home",
  inventory: null,
  groupSummary: null,
  version: 0,
  job: null,
  unverifiedOpen: false,
  groupsTab: "series",
  setGroupsTab: (groupsTab) => set({ groupsTab }),
  setStage: (stage) => set({ stage }),
  setUnverifiedOpen: (v) => set({ unverifiedOpen: v }),
  bump: () => set((s) => ({ version: s.version + 1 })),
  closeSession: () => set({ session: null, folderSelection: null, inventory: null, groupSummary: null, stage: "home" }),

  refresh: async () => {
    const st = await call<SessionState>("session_state");
    if (!st.open) {
      set({ session: null, folderSelection: null, inventory: null, groupSummary: null });
      return;
    }
    let inventory: InventorySummary | null = null;
    let groupSummary: GroupSummary | null = null;
    if (st.scan_completed || (st.file_count ?? 0) > 0) {
      inventory = await call<InventorySummary>("inventory_summary");
    }
    if (st.extensions?.analyze?.analyzed) {
      groupSummary = await call<GroupSummary>("group_summary");
    }
    set((s) => ({
      session: st, inventory, groupSummary, version: s.version + 1,
      folderSelection: s.session?.session_id === st.session_id ? s.folderSelection : null,
    }));
  },

  runJob: async (kind, params = {}) => {
    const started = await call<JobState>("job_start", { kind, params });
    return get().resumeJob(started);
  },

  resumeJob: async (job) => {
    set({ job });
    let cur = job;
    try {
      while (cur.state === "running") {
        await sleep(400);
        try {
          cur = await call<JobState>("job_status", { id: cur.id });
        } catch (e) {
          if (e instanceof ApiError && e.code === "unknown_job") break;
          throw e;
        }
        set({ job: cur });
      }
    } finally {
      set({ job: null });
      await get().refresh().catch(() => undefined);
    }
    return cur;
  },

  cancelJob: async () => {
    const j = get().job;
    if (!j) return;
    await call("job_cancel", { id: j.id });
  },
}));

/** ジョブの失敗を文にする。 */
export function jobErrorText(j: JobState): string {
  if (!j.error) return "";
  if (typeof j.error === "string") return j.error;
  if (j.error.code === "job_running") return jobRunningText(j.error.message);
  if (j.error.code === "internal") {
    return "思わぬエラーが起きました。「出力」画面の「ログの場所を開く」で記録を確かめ、担当者に知らせてください。";
  }
  return j.error.message;
}

/** 整理案を書き換える処理と同時に動かせないジョブ（整理の担当の _BLOCKING_JOBS と同じ）。 */
export const PLAN_EDIT_JOBS = ["plan_update_choices", "plan_move_branch", "plan_move_files", "plan_rule_delete", "naming_import"];
export const PLAN_BLOCKING_JOBS = ["scan", "analyze", "execute", "undo", "quarantine", "trash_dups", ...PLAN_EDIT_JOBS, "plan_propose", "plan_create", "plan_ai_export", "plan_ai_import"];

/** 今のジョブが終わる（store の job が null になる）まで待つ。 */
export function waitJobEnd(): Promise<void> {
  return new Promise((res) => {
    if (!useApp.getState().job) return res();
    const un = useApp.subscribe((s) => {
      if (!s.job) {
        un();
        res();
      }
    });
  });
}

/**
 * API を呼び、大きな調査で use_job が返ったら、同じ params のジョブ（kind）で動かして結果を返す。
 * 進み具合と取り消しは上の帯（JobBar）で出す。取り消されたら { cancelled: true }。失敗は ApiError で投げる。
 * reuse を付けると、同じ kind のジョブがすでに動いているとき（開き直したときなど）はその終わりを待って API を呼び直す。
 */
export async function callOrJob<T>(
  method: string,
  params: Record<string, unknown>,
  opts: { reuse?: boolean; onJob?: () => void } = {},
): Promise<{ value: T } | { cancelled: true }> {
  try {
    return { value: await call<T>(method, params) };
  } catch (e) {
    if (!(e instanceof ApiError) || e.code !== "use_job") throw e;
  }
  const st = useApp.getState();
  if (opts.reuse && st.job && st.job.kind === method) {
    await waitJobEnd();
    try {
      return { value: await call<T>(method, params) };
    } catch (e) {
      if (!(e instanceof ApiError) || e.code !== "use_job") throw e;
    }
  }
  // ジョブで動かす前に知らせる（ダイアログを閉じ、上の帯の「止める」を押せるようにするなど）
  opts.onJob?.();
  const j = await useApp.getState().runJob(method, params);
  if (j.state === "done") return { value: j.result as T };
  if (j.state === "cancelled") return { cancelled: true };
  const code = j.error && typeof j.error === "object" ? j.error.code : "job_failed";
  throw new ApiError(code, jobErrorText(j) || "処理が途中で止まりました");
}
