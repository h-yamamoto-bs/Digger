import assert from "node:assert/strict";
import { test } from "node:test";
import { ViewCache } from "../../src/api/viewCache.ts";

test("同じ画面と条件は通信中も完了後も共用し、検索・ページが違えば取り直す", async () => {
  const cache = new ViewCache();
  let calls = 0;
  const read = (q, offset) => cache.read("group_list", { filter: { q }, offset }, async () => ++calls);
  assert.deepEqual(await Promise.all([read("東京", 0), read("東京", 0)]), [1, 1]);
  assert.equal(await read("東京", 0), 1);
  assert.equal(await read("大阪", 0), 2);
  assert.equal(await read("大阪", 80), 3);
  assert.equal(calls, 3);
});

test("調査を切り替えた後に前の応答が到着しても同じ番号の新しいデータを守る", async () => {
  const cache = new ViewCache();
  let finish, fail;
  const old = cache.read("plan_list", {}, () => new Promise(resolve => { finish = resolve; }));
  const failed = cache.read("plan_detail", { plan_id: 1 }, () => new Promise((_, reject) => { fail = reject; }));
  cache.clear();
  await cache.read("plan_list", {}, async () => "new");
  await cache.read("plan_detail", { plan_id: 1 }, async () => "new detail");
  finish("old");
  fail(new Error("old error"));
  await old;
  await assert.rejects(failed, /old error/);
  assert.equal(cache.peek("plan_list"), "new");
  assert.equal(cache.peek("plan_detail", { plan_id: 1 }), "new detail");
});

test("失敗は再試行し、処理中の中間結果は残さない", async () => {
  const cache = new ViewCache();
  await assert.rejects(cache.read("plan_list", {}, async () => { throw new Error("error"); }));
  let calls = 0;
  const read = () => cache.read("plan_list", {}, async () => ++calls);
  assert.equal(await read(), 1);
  cache.pause(true);
  assert.equal(await read(), 2);
  assert.equal(await read(), 3);
  cache.pause(false);
  assert.equal(await read(), 4);
  assert.equal(await read(), 4);
});

test("履歴の期限とページ数の上限を超えたときだけ、古い項目から再取得する", async t => {
  let now = 1;
  t.mock.method(Date, "now", () => now);
  const cache = new ViewCache();
  await cache.read("session_list", {}, async () => 1);
  await cache.read("plan_list", {}, async () => 2);
  now += 16_000;
  assert.equal(cache.peek("session_list"), undefined);
  assert.equal(cache.peek("plan_list"), 2);
  for (let id = 1; id <= 47; id++) await cache.read("group_detail", { id }, async () => id);
  assert.equal(cache.peek("plan_list"), 2);
  await cache.read("group_detail", { id: 48 }, async () => 48);
  assert.equal(cache.peek("group_detail", { id: 1 }), undefined);
  assert.equal(cache.peek("plan_list"), 2);
  now += 300_000;
  assert.equal(cache.peek("plan_list"), undefined);
});
