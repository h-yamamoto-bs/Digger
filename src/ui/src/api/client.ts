import { JOB_KIND_LABEL } from "../lib/format";
import { ViewCache, type ViewMethod } from "./viewCache";
/**
 * 処理側（Python）の API を呼ぶ唯一の層。
 *
 * - 窓（pywebview）：window.pywebview.api.call(method, params)
 * - 開発用 HTTP：POST /api/<method>（URL の ?token= をヘッダーで送る）
 *
 * どちらでも戻り値は {ok, data} か {ok: false, error: {code, message}}。
 * 失敗は ApiError として投げる。画面には code ではなく userMessage() の文を出す。
 */

type Envelope<T> = { ok: true; data: T } | { ok: false; error: { code: string; message: string } };

interface PywebviewApi {
  call(method: string, params: unknown): Promise<Envelope<unknown>>;
}

declare global {
  interface Window {
    pywebview?: { api?: PywebviewApi };
  }
}

export class ApiError extends Error {
  code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
    this.name = "ApiError";
  }
}

const params = new URLSearchParams(window.location.search);
const token = params.get("token");

export type Transport = "pywebview" | "http";

let readyPromise: Promise<Transport> | null = null;

function waitForPywebview(timeoutMs: number): Promise<boolean> {
  const connected = () => typeof window.pywebview?.api?.call === "function";
  if (connected()) return Promise.resolve(true);
  return new Promise((resolve) => {
    const done = (ok: boolean) => {
      window.removeEventListener("pywebviewready", onReady);
      clearInterval(timer);
      clearTimeout(limit);
      resolve(ok);
    };
    const onReady = () => { if (connected()) done(true); };
    const timer = setInterval(onReady, 50);
    const limit = setTimeout(() => done(connected()), timeoutMs);
    window.addEventListener("pywebviewready", onReady);
  });
}

/** どちらの経路で呼ぶかを決める（最初の 1 回だけ）。 */
export function ready(): Promise<Transport> {
  if (!readyPromise) {
    readyPromise = (async () => {
      if (token) return "http";
      if (await waitForPywebview(8000)) return "pywebview";
      throw new ApiError(
        "no_backend",
        "Digger の本体とつながりませんでした。Digger を閉じて、もう一度起動してください。ファイルは変わっていません。",
      );
    })().catch((error: unknown) => {
      // 接続失敗は次の「もう一度つなぐ」に持ち越さない。ファイル操作は再送しない。
      readyPromise = null;
      throw error;
    });
  }
  return readyPromise;
}

async function callHttp<T>(method: string, body: unknown): Promise<Envelope<T>> {
  let res: Response;
  try {
    res = await fetch(`/api/${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Digger-Token": token ?? "" },
      body: JSON.stringify(body ?? {}),
    });
  } catch {
    throw new ApiError(
      "network",
      "Digger の本体が止まりました。Digger を開き直してください。読み取りは途中から続けられます。ファイルは変わっていません。",
    );
  }
  if (res.status === 401) {
    throw new ApiError("unauthorized", "Digger の本体とつながりませんでした。Digger を開き直してください。");
  }
  try {
    return (await res.json()) as Envelope<T>;
  } catch {
    throw new ApiError("bad_response", "Digger の本体から読めない返事が来ました。Digger を開き直してください。");
  }
}

export const views = new ViewCache();

export function readView<T>(method: ViewMethod, body: Record<string, unknown> = {}): Promise<T> {
  return views.read(method, body, () => call<T>(method, body));
}

/** 表示済みのページは次の描画を待たずに返し、再表示の一瞬だけ出る読み込み表示をなくす。 */
export function viewPage<T>(method: ViewMethod, body: Record<string, unknown>): T | Promise<T> {
  return views.peek<T>(method, body) ?? readView<T>(method, body);
}

// 同期の編集も画面をまたぐ。処理中に届いた読み取りも、終了時に破棄する。
const writes = new Set([
  "session_create", "session_open", "session_close", "session_delete", "job_start",
  "group_edit", "group_create", "group_output_set", "override_undo", "rules_set", "sensitive_judge",
  "plan_propose", "plan_create", "plan_update_levels", "plan_duplicate", "plan_delete", "plan_rename",
  "plan_reject", "plan_unreject", "plan_approve_level", "plan_skip_rest", "plan_reproposal",
  "plan_move_branch", "plan_move_file", "plan_move_files", "plan_update_choices", "plan_rule_delete",
  "naming_import", "plan_ai_import",
  "preflight", "quarantine_plan", "trash_dups_plan", "execution_discard",
]);

export async function call<T = unknown>(method: string, body: Record<string, unknown> = {}): Promise<T> {
  if (!writes.has(method)) return request<T>(method, body);
  views.clear();
  try {
    return await request<T>(method, body);
  } finally {
    views.clear();
  }
}

async function request<T>(method: string, body: Record<string, unknown>): Promise<T> {
  const t = await ready();
  let env: Envelope<T>;
  if (t === "http") {
    env = await callHttp<T>(method, body);
  } else {
    try {
      env = (await window.pywebview!.api!.call(method, body)) as Envelope<T>;
    } catch {
      throw new ApiError("bridge", "Digger の本体が応えませんでした。Digger を開き直してください。ファイルは変わっていません。");
    }
  }
  if (!env || typeof env !== "object") throw new ApiError("bad_response", "Digger の本体から読めない返事が来ました。Digger を開き直してください。");
  if (env.ok) return env.data;
  throw new ApiError(env.error.code, env.error.message);
}

/**
 * 「ほかの処理が動いています」の文（job_running）。何が動いているかを画面の言葉で書き、終わるまで待つことを添える。
 * 本体の文には処理の内部の名前（例「（analyze）」）が入ることがあるので、そのままは出さない。
 */
export function jobRunningText(message: string | null | undefined): string {
  const m = message ?? "";
  const inParen = m.match(/処理（([^）]+)）/)?.[1];
  const before = m.match(/^(.+?)が動いて/)?.[1];
  const raw = inParen ?? (before && !/^(別の|ほかの)?処理/.test(before) ? before : undefined);
  const label = raw ? (JOB_KIND_LABEL[raw] ?? (/^[a-z_]+$/.test(raw) ? undefined : raw)) : undefined;
  const what = label ? `「${label}」` : "ほかの処理";
  return `${what}が動いています。終わるまで待ってから、もう一度操作してください（上の帯に進み具合が出ているときは、「止める」で止めることもできます）。`;
}

/** 利用者に見せる文。コードは出さず、次にできることを添える。 */
export function userMessage(e: unknown): string {
  if (e instanceof ApiError) {
    switch (e.code) {
      case "job_running":
        return jobRunningText(e.message);
      case "internal":
        return "思わぬエラーが起きました。「出力」画面の「ログの場所を開く」で記録を確かめ、担当者に知らせてください。";
      case "session_locked":
        return "この調査は別の Digger の窓で開かれています。そちらを閉じてから開いてください。";
      case "no_session":
        return "調査が開かれていません。ホームで調査を開いてください。";
      case "target_list_failed":
        return "対象の一覧を保存できなかったため、実行を作りませんでした。Digger の保存場所の空き容量と書き込みの許可を確かめてから、もう一度「事前確認をする」からやり直してください。";
      case "target_list_missing":
        return "保存した対象の一覧が見つかりません。もう一度「事前確認をする」から対象の一覧を作り直してから実行してください。";
      case "relative_root":
      case "not_a_folder":
      case "invalid_root":
        return e.message;
      case "target_list_changed":
        return "対象の一覧を作った後に、対象が変わりました。もう一度「事前確認をする」から対象の一覧を作り直してください。";
      case "ledger_too_new":
        return "この調査は新しい版の Digger で作られたため開けません。新しい版で開いてください。";
      default:
        return e.message;
    }
  }
  if (e instanceof Error) return e.message;
  return String(e);
}

/** ブラウザのダウンロードへ直接渡す。URLに鍵を残さず、巨大なZIPもJSのメモリに展開しない。 */
export function downloadZip(id: number, executionToken: string, onError: (message: string) => void) {
  if (!token) return;
  const frame = document.createElement("iframe");
  frame.name = "digger-archive-" + crypto.randomUUID();
  frame.hidden = true;
  frame.onload = () => {
    const error = frame.contentDocument?.body?.textContent;
    if (error) onError(error);
  };
  document.body.append(frame);
  const form = document.createElement("form");
  form.action = "/download/zip";
  form.method = "post";
  form.target = frame.name;
  for (const [name, value] of Object.entries({ token, execution_id: String(id), execution_token: executionToken })) {
    const input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    input.value = value;
    form.append(input);
  }
  document.body.append(form);
  form.submit();
  form.remove();
  window.setTimeout(() => frame.remove(), 60 * 60 * 1000);
}

export const canDownloadZip = !!token;
