// ui で npm run build 後に npx playwright test tests/group-decisions.spec.mjs
// 製品の画面を使う。原本も台帳も一時フォルダ内で、実際のごみ箱には送らない。
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createInterface } from "node:readline";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const app = fileURLToPath(new URL("../../", import.meta.url));
const windows = process.platform === "win32";
const venv = path.join(app, ".venv", windows ? "Scripts/python.exe" : "bin/python");
const python = process.env.PYTHON || (fs.existsSync(venv) ? venv : windows ? "python" : "python3");

test("まとまりで判断し、調査全体に対する出力比率を整理案でも確認できる", async ({ page }) => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "digger-test-"));
  const root = path.join(tmp, "対象");
  const original = new Map();
  function write(name, text) {
    const file = path.join(root, name);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, text);
    original.set(file, text);
  }
  const body = "春の展示会の出展計画です。広報用パネルのデザインを決め、来場人数を確認し会場を決定します。受付の人員配置と展示什器の輸送費も確認します。";
  for (const version of [1, 2, 10]) {
    write(`受信/展示会出展計画_v${version}.txt`, body + `予算は${version}万円です。`);
  }
  write("保存/展示会出展計画_v1.txt", body + "予算は1万円です。");
  for (const name of ["北町商会", "東山印刷", "海辺企画"]) {
    write(`${name}/会場案内.txt`, "会場の受付でご招待券をお見せください。");
    write(`${name}/申込書.txt`, `備品申込書\n氏名：${name}担当\n所属：${name}\n利用日時：来月\n希望品：${name}用の封筒`);
  }
  const server = spawn(python, ["-m", "digger", "serve", "--port", "0"], {
    cwd: app, stdio: ["ignore", "pipe", "inherit"],
    env: { ...process.env, DIGGER_HOME: path.join(tmp, "台帳"), DIGGER_NO_OPEN: "1", PYTHONUTF8: "1" },
  });
  const stopped = once(server, "close");
  try {
    const [line] = await once(createInterface({ input: server.stdout }), "line", { signal: AbortSignal.timeout(15000) });
    const url = line.match(/http:\/\/127\.0\.0\.1:\d+\/\?token=\S+/)?.[0];
    expect(url).toBeTruthy();
    const calls = [];
    page.on("request", request => {
      const endpoint = new URL(request.url()).pathname;
      if (endpoint.startsWith("/api/")) calls.push(endpoint.slice(5));
    });
    const stage = name => page.locator("nav").getByRole("tab", { name, exact: true }).click();
    await page.goto(url);
    const button = (name) => page.getByRole("button", { name, exact: typeof name === "string" });
    const ratio = page.getByRole("group", { name: "出力の見込み" });
    await page.getByRole("textbox", { name: "調査対象" }).fill(root);
    await button("開始").click();
    await expect(ratio).toHaveAttribute("data-included", "7", { timeout: 30000 });
    expect(calls).not.toContain("file_list");
    calls.length = 0;
    await button(/^残す版を選ぶ/).click();
    await expect(button("最新だけ残す")).toBeEnabled();
    expect(calls.filter(method => ["group_list", "group_detail", "override_list"].includes(method)).sort())
      .toEqual(["group_detail", "group_list"]);
    calls.length = 0;
    await stage("調査");
    await stage("まとまり");
    await expect(button("最新だけ残す")).toBeEnabled();
    expect(calls).toEqual([]);
    await button("最新だけ残す").click();
    await expect(ratio).toHaveAttribute("data-included", "5");
    await expect(ratio).toContainText("50%");
    await expect(page.locator(".dg-latest-file")).toContainText("v10.txt");
    expect(calls).toContain("group_detail");
    await page.getByRole("tab", { name: /^同じ中身/ }).click();
    await button("削除しない").click();
    await expect(button("削除するファイルを選ぶ")).toBeDisabled();
    await button("「削除しない」を解除").click();
    await button("削除するファイルを選ぶ").click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.locator(".dg-duplicates")).toHaveCount(1);
    await expect(dialog.getByRole("checkbox", { checked: true })).toHaveCount(0);
    await dialog.getByRole("button", { name: "閉じる" }).click();
    await page.getByRole("tab", { name: /同じ様式/ }).click();
    await expect(page.getByText("同じ様式は一つのフォルダへ")).toBeVisible();
    await button("整理案へ進む").click();
    await button("自動で提案する").click();
    const actual = page.getByRole("group", { name: "整理案全体の出力" });
    await expect(actual).toHaveAttribute("data-included", "5");
    await expect(actual).toHaveAttribute("data-total", "10");
    const file = page.locator(".dg-file strong").first();
    await expect(file).toBeVisible();
    await stage("調査");
    calls.length = 0;
    await stage("整理案");
    await expect(file).toBeVisible();
    await expect(actual).toHaveAttribute("data-included", "5");
    expect(calls).toEqual([]);
    await button("整理案のほかの操作").click();
    await page.getByRole("menuitem", { name: "整理案の名前を変える" }).click();
    await page.getByRole("dialog").getByRole("textbox").fill("試験用の整理案");
    await button("名前を保存").click();
    await expect(page.locator(".dg-plan-name").first()).toHaveText("試験用の整理案");
    await expect(file).toBeVisible();
    await stage("調査");
    await stage("整理案");
    await expect(page.locator(".dg-plan-name").first()).toHaveText("試験用の整理案");
    expect(calls).toContain("plan_rename");
    expect(calls.filter(method => method === "plan_list")).toHaveLength(1);
    expect(calls).not.toContain("group_summary");
    expect(calls).not.toContain("inventory_summary");
    await stage("実行");
    await expect.poll(() => calls.includes("execution_defaults") && calls.includes("execution_list")).toBeTruthy();
    await button("この調査を閉じる").click();
    await expect(page.getByRole("textbox", { name: "調査対象" })).toBeVisible();
    calls.length = 0;
    await button(/の調査を開く$/).click();
    await stage("整理案");
    await expect(file).toBeVisible();
    expect(calls).toContain("plan_list");
    expect(calls).toContain("plan_destinations");
    for (const [file, text] of original) expect(fs.readFileSync(file, "utf8")).toBe(text);
  } finally {
    server.kill("SIGINT");
    await stopped;
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});
