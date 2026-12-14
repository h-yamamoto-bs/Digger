/** 画面表示専用。抜粋を含む一覧もこのウィンドウのメモリにのみ保持する。事前確認や実行は必ず本体に問い合わせる。 */
export type ViewMethod =
  | "app_info" | "session_list" | "group_list" | "group_detail" | "file_list"
  | "plan_list" | "plan_detail" | "plan_tree" | "plan_destinations" | "plan_unplaced";

type Entry = { result: Promise<unknown>; value?: unknown; expires: number };

export class ViewCache {
  private entries = new Map<string, Entry>();
  private paused = false;

  clear() {
    this.entries.clear();
  }

  pause(paused: boolean) {
    this.paused = paused;
    this.clear();
  }

  private find(key: string) {
    const hit = this.entries.get(key);
    if (!hit) return;
    this.entries.delete(key);
    if (Date.now() >= hit.expires) return;
    this.entries.set(key, hit);
    return hit;
  }

  peek<T>(method: ViewMethod, params: object = {}): T | undefined {
    return this.find(method + JSON.stringify(params))?.value as T | undefined;
  }

  read<T>(method: ViewMethod, params: object, load: () => Promise<T>): Promise<T> {
    if (this.paused) return load();
    const key = method + JSON.stringify(params);
    const hit = this.find(key);
    if (hit) return hit.result as Promise<T>;
    const result = load();
    // 別ウィンドウで増減し得る履歴は短めにする。検索・ページ送りを続けても保持量に上限を設ける。
    const entry: Entry = { result, expires: Date.now() + (method === "session_list" ? 15_000 : 300_000) };
    this.entries.set(key, entry);
    if (this.entries.size > 48) this.entries.delete(this.entries.keys().next().value!);
    result.then(
      value => { entry.value = value; },
      () => {
        // 失敗は次回再試行。破棄したリクエストの遅い応答で、新しい同名の項目を消さない。
        if (this.entries.get(key) === entry) this.entries.delete(key);
      },
    );
    return result;
  }
}
