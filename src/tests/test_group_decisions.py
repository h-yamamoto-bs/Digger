"""調査・まとまり・整理案・実出力を通す。実際のごみ箱や利用者の台帳は使わない。"""
import json
import os
from pathlib import Path
from zipfile import ZipFile

import pytest

from digger.api import Api
from digger.cli_support import run_job
from digger.errors import ApiError
from digger.execute import fsops
from digger.jobs import Progress


def call(api, method, **params):
    r = api.call(method, params)
    assert r["ok"], (method, r)
    return r["data"]


def job(api, method, **params):
    return run_job(api.ctx, method, params, Progress())


def write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def scan(api, root):
    call(api, "session_create", root=str(root))
    job(api, "scan", workers=1)
    job(api, "analyze")


def group(api, kind, index=0):
    g = call(api, "group_list", kind=kind)["items"][index]
    return call(api, "group_detail", id=g["id"], limit=1)


def choose(api, g, mode):
    return call(api, "group_output_set", kind=g["kind"], group_id=g["id"], mode=mode, token=g["output"]["token"])


def choose_all(api, kind, mode):
    s = call(api, "group_summary")["output"][kind]
    return call(api, "group_output_set", kind=kind, mode=mode, all_groups=True, token=s["token"])


def approved(api, level):
    p = call(api, "plan_create", levels=[level])
    for lv in range(1, p["review_levels"] + 1):
        call(api, "plan_approve_level", plan_id=p["id"], level=lv)
    return call(api, "plan_detail", plan_id=p["id"])


def execute(api, pf):
    return job(api, "execute", execution_id=pf["execution_id"], execution_token=pf["execution_token"],
               confirm_folders=pf["selected_folders"])


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("DIGGER_HOME", str(tmp_path / "記録"))
    monkeypatch.setenv("DIGGER_NO_OPEN", "1")
    api = Api(mode="cli")
    try:
        yield api, tmp_path / "元"
    finally:
        api.close()


BODY = "春の展示会の出展計画です。広報用パネルのデザインを決め、来場人数を確認し会場を決定します。受付の人員配置と展示什器の輸送費も確認します。"


@pytest.fixture
def files(desk):
    api, root = desk
    for i in [10, 2, 1]:  # 更新時刻よりも名前の数値版を優先
        write(root, f"資料/展示会出展計画_v{i}.txt", BODY + f"予算は{i}万円です。")
    write(root, "保存/展示会出展計画_v1.txt", BODY + "予算は1万円です。")
    for folder in ("A", "B", "B/控え"):
        write(root, folder + "/会場案内.txt", "会場の受付でご招待券をお見せください。")
    write(root, "別件/利用規約.txt", "施設ご利用にあたっての注意事項")
    scan(api, root)
    return api, root


def test_protected_groups_never_reenter_bulk_or_prepared_trash(files, monkeypatch):
    api, root = files
    sent = []
    monkeypatch.setattr(fsops, "trash_support", lambda root: (True, ""))
    monkeypatch.setattr(fsops, "send_to_trash", sent.append)
    d = group(api, "dup")
    args = {"group_id": d["id"], "sha256": d["gkey"]}
    page = call(api, "trash_dups_preview", **args)
    assert page["total"] == 1 and page["copies"] == 2
    assert call(api, "trash_dups_preview", group_id=d["id"], sha256="0" * 64)["total"] == 0
    sample = page["items"][0]
    args = dict(mode="trash", file_ids=[sample["copy_items"][0]["file_id"]],
                keep_file_ids=[sample["rep_file_id"]], generation=page["generation"])
    prior = call(api, "trash_dups_plan", **args)
    assert choose(api, d, "keep")["changed"] == 1
    assert not api.call("trash_dups_plan", args)["ok"]
    with pytest.raises(ApiError) as err:
        job(api, "trash_dups", execution_id=prior["execution_id"], execution_token=prior["execution_token"], confirm=True)
    assert err.value.code == "target_list_changed"
    assert not sent and len(list(root.rglob("*.txt"))) == 8
    assert call(api, "trash_dups_preview")["total"] == 1
    choose_all(api, "dup", "keep")
    assert call(api, "trash_dups_preview")["total"] == 0
    choose(api, group(api, "dup"), "pending")
    assert call(api, "trash_dups_preview")["total"] == 1
    choose_all(api, "dup", "pending")
    assert call(api, "trash_dups_preview")["total"] == 2


def test_series_scope_reopen_and_membership_change(files):
    api, root = files
    s = call(api, "group_summary")
    assert s["output_estimate"] == 5 and s["output"]["series"]["total"] == 1
    g = group(api, "series")
    assert g["output"]["latest_path"].endswith("v10.txt")
    assert g["output"]["older_count"] == 3 and len(g["members"]) == 1
    assert choose(api, g, "latest")["layout_changed"]
    assert call(api, "group_summary")["output_estimate"] == 3
    assert api.call("group_output_set", dict(group_id=g["id"], kind="series", mode="all",
                                              token=g["output"]["token"]))["error"]["code"] == "groups_changed"
    sid = api.ctx.session_id
    call(api, "session_close")
    call(api, "session_open", id=sid)
    job(api, "analyze")
    assert group(api, "series")["output"]["mode"] == "latest"
    write(root, "新着/展示会出展計画_v11.txt", BODY + "予算は11万円です。")
    job(api, "scan", workers=1)
    job(api, "analyze")
    after = group(api, "series")["output"]
    assert after["mode"] == "pending" and after["latest_path"].endswith("v11.txt")
    assert call(api, "plan_create", levels=["@work"])["items"]["leave"] == 0


def test_changed_version_selection_stops_a_preflight(files, tmp_path):
    api, root = files
    p = approved(api, "orig1")
    dest = tmp_path / "整理先"
    pf = call(api, "preflight", plan_id=p["id"], mode="copy", dest_root=str(dest))
    choose_all(api, "series", "latest")
    assert call(api, "plan_detail", plan_id=p["id"])["stale_reason"] == "output_changed"
    with pytest.raises(ApiError) as err:
        execute(api, pf)
    assert err.value.code == "plan_stale" and not dest.exists()
    assert choose_all(api, "series", "all")["layout_changed"]
    assert call(api, "plan_create", levels=["@work"])["items"]["place"] == 5


@pytest.mark.parametrize("mode,policy,count", [("copy", "collect", 3), ("copy", "keep_all", 5),
                                               ("move", "collect", 5), ("zip", "collect", 3)])
def test_output_count_and_exclusions_on_disk(files, tmp_path, mode, policy, count):
    api, root = files
    choose(api, group(api, "series"), "latest")
    plan = approved(api, "@work")
    assert plan["items"] == {"place": 3, "leave": 3, "dup_copy": 2}
    left = call(api, "plan_unplaced", plan_id=plan["id"])
    assert {f["leave_reason"] for f in left["items"]} == {"older_version"}
    detail = call(api, "plan_file", plan_id=plan["id"], file_id=left["items"][0]["file_id"])
    assert detail["leave_reason"] == "older_version" and "最新だけ残す" in detail["leave_reason_text"]
    dest = tmp_path / ("整理先.zip" if mode == "zip" else "整理先")
    pf = call(api, "preflight", plan_id=plan["id"], mode=mode, dest_root=str(dest), options={"dup_policy": policy})
    assert pf["scope_total"] == 8 and pf["files_planned"] == count and pf["skipped"]["older_version"] == 3
    execute(api, pf)
    result = call(api, "execution_detail", id=pf["execution_id"])
    assert result["scope_total"] == 8 and result["files_done"] == count
    if mode == "zip":
        with ZipFile(dest) as z:
            names = [p for p in z.namelist() if p.endswith(".txt")]
    else:
        names = [str(p) for p in dest.rglob("*.txt")]
    assert len(names) == count and any(p.endswith("v10.txt") for p in names)
    assert not any(p.endswith(("v1.txt", "v2.txt")) for p in names)
    assert len(list(root.rglob("*_v1.txt"))) == 2 and len(list(root.rglob("*_v2.txt"))) == 1


def test_selected_branch_and_ai_export_use_the_same_exclusions(files, tmp_path):
    api, root = files
    choose_all(api, "series", "latest")
    p = approved(api, "orig1")
    nodes = call(api, "plan_tree", plan_id=p["id"])["children"]
    branch = next(x for x in nodes if x["name"] == "資料")
    pf = call(api, "preflight", plan_id=p["id"], node_ids=[branch["id"]], plan_version=p["updated_at"],
              mode="zip", dest_root=str(tmp_path / "選択.zip"))
    assert pf["scope_total"] == 8 and pf["files_planned"] == 1
    execute(api, pf)
    assert call(api, "execution_detail", id=pf["execution_id"])["files_done"] == 1
    out = job(api, "plan_ai_export", dir=str(tmp_path / "依頼"))
    data = json.loads((Path(out["dir"]) / "input.json").read_text(encoding="utf-8"))
    assert len(data["files"]) == 3
    assert not any(r["name"].endswith(("v1.txt", "v2.txt")) for r in data["files"])


@pytest.mark.parametrize("style", ["work", "case", "year", "dept"])
def test_filled_forms_are_not_revisions_and_go_together(desk, style):
    api, root = desk
    for i, dept in enumerate(("営業部", "総務部", "開発部"), 1):
        write(root, f"{dept}/申請書 ({i}).txt", f"備品利用申請書\n氏名：担当{i}\n所属：{dept}\n利用日時：202{i}年5月12日\n"
              f"個数：{i*3}点\n備品番号：{i+10}\n確認欄：確認済み")
    scan(api, root)
    assert call(api, "group_list", kind="series")["total"] == 0
    assert group(api, "template")["file_count"] == 3
    p = call(api, "plan_create", levels=["@" + style])
    rows = api.ctx.conn.execute("SELECT node_id,action FROM plan_items WHERE plan_id=?", (p["id"],)).fetchall()
    assert len(rows) == 3 and {r["action"] for r in rows} == {"place"} and len({r["node_id"] for r in rows}) == 1


def test_tied_modification_time_never_drops_a_version(desk):
    api, root = desk
    for i in (1, 2):
        path = write(root, f"{i}/春季展示会の出展計画書.txt", BODY + f"予算は{i}万円です。")
        os.utime(path, (1700000000, 1700000000))
    scan(api, root)
    g = group(api, "series")
    assert g["output"]["reason"] and not g["output"]["latest_path"]
    r = api.call("group_output_set", {"kind": "series", "group_id": g["id"], "mode": "latest",
                                      "token": g["output"]["token"]})
    assert r["error"]["code"] == "latest_uncertain"
    assert choose_all(api, "series", "latest")["skipped"] == 1
    assert call(api, "plan_create", levels=["@work"])["items"]["place"] == 2


def test_named_latest_beats_shallower_identical_copy(desk):
    api, root = desk
    write(root, "展示会出展計画_v1.txt", BODY + "第1会場で開催を予定しています。")
    final = BODY + "第2会場での開催が決定しました。"
    write(root, "展示会出展計画_v2.txt", final)
    write(root, "承認/展示会出展計画_v10.txt", final)
    scan(api, root)
    g = group(api, "series")
    assert g["output"]["latest_path"].endswith("_v10.txt")
    choose(api, g, "latest")
    p = call(api, "plan_create", levels=["@work"])
    placed = api.ctx.conn.execute("SELECT dest_name FROM plan_items WHERE plan_id=? AND action='place'", (p["id"],))
    assert [r[0] for r in placed] == ["展示会出展計画_v10.txt"]
    assert p["items"] == {"place": 1, "leave": 2, "dup_copy": 0}
    assert call(api, "group_summary")["output_estimate"] == 1
    assert call(api, "trash_dups_preview")["items"][0]["rep"].endswith("_v10.txt")


def test_latest_filename_protected_even_if_deletion_prepared_before_choice(desk, monkeypatch, tmp_path):
    api, root = desk
    monkeypatch.setattr(fsops, "trash_support", lambda path: (True, ""))
    trash = tmp_path / "仮のごみ箱"
    monkeypatch.setattr(fsops, "send_to_trash", lambda path: Path(path).rename(trash))
    write(root, "展示会出展計画_v1.txt", BODY + "初版")
    old = write(root, "展示会出展計画_v2.txt", BODY + "完成しました。")
    latest = write(root, "承認/展示会出展計画_v10.txt", BODY + "完成しました。")
    write(root, "別件/説明.txt", "無関係な内容です。")
    write(root, "別件/説明のコピー.txt", "無関係な内容です。")
    scan(api, root)
    pv = call(api, "trash_dups_preview", q="展示会")
    first = pv["items"][0]
    assert first["rep"] == old.name and not first["latest_protected"]
    args = dict(mode="trash", file_ids=[first["copy_items"][0]["file_id"]],
                keep_file_ids=[first["rep_file_id"]], generation=pv["generation"])
    previous = call(api, "trash_dups_plan", **args)
    choose_all(api, "series", "latest")
    assert api.call("trash_dups_plan", args)["error"]["code"] == "target_list_changed"
    with pytest.raises(ApiError) as error:
        job(api, "trash_dups", execution_id=previous["execution_id"], execution_token=previous["execution_token"],
            confirm=True)
    assert error.value.code == "target_list_changed" and latest.is_file() and not trash.exists()
    current = call(api, "trash_dups_preview", group_id=first["group_id"], sha256=first["sha256"])["items"][0]
    assert current["latest_protected"] and current["rep"] == latest.relative_to(root).as_posix()
    pf = call(api, "trash_dups_plan", mode="trash", file_ids=[first["rep_file_id"]],
              keep_file_ids=[current["rep_file_id"]], generation=pv["generation"])
    job(api, "trash_dups", execution_id=pf["execution_id"], execution_token=pf["execution_token"], confirm=True)
    assert not old.exists() and trash.read_bytes() == latest.read_bytes()
    assert len(list((root / "別件").glob("*.txt"))) == 2


@pytest.mark.parametrize("mode, policy", [("copy", "collect"), ("move", "collect"), ("copy", "keep_all")])
def test_excluding_one_copy_updates_ratio_before_preflight(files, tmp_path, mode, policy):
    api, _ = files
    choose_all(api, "series", "latest")
    p = approved(api, "@work")
    copy = call(api, "plan_unplaced", plan_id=p["id"], action="dup_copy")["items"][0]
    args = dict(plan_id=p["id"], plan_version=p["updated_at"], mode=mode,
                options={"dup_policy": policy}, exclude_file_ids=[copy["file_id"]])
    estimate = call(api, "output_count", **args)
    pf = call(api, "preflight", **args, dest_root=str(tmp_path / "出力"))
    assert pf["scope_total"] == 8 and pf["files_planned"] == estimate["included"] == 2


def test_independent_revision_choices_inside_one_form_group(desk):
    api, root = desk
    for n, name in enumerate(("大山", "中島", "新田"), 1):
        for version in (1, 2):
            write(root, f"受信{n}/{name}製作所_作業票_v{version}.txt",
                  f"作業依頼書\n申請者：{name}\n部署名：設計{n}課\n作業番号：{100+n}\n見積額：{version*10}万円\n"
                  f"担当者：{name}太郎\n備考：注文金額に変更がありました。担当者への返信をお願いします。")
    scan(api, root)
    assert group(api, "template")["file_count"] == 6
    summary = call(api, "group_summary")["output"]["series"]
    assert summary["eligible"] == summary["total"] == 3
    second = group(api, "series", 1)
    choose(api, second, "latest")
    assert group(api, "series", 0)["output"]["mode"] == "pending"
    assert group(api, "series", 1)["output"]["mode"] == "latest"
    assert group(api, "series", 2)["output"]["mode"] == "pending"
    assert call(api, "group_summary")["output_estimate"] == 5
    # 同じ画面を開いたままの古い一括操作は、直後の個別判断を取り消さない。
    r = api.call("group_output_set", dict(kind="series", mode="all", all_groups=True, token=summary["token"]))
    assert r["error"]["code"] == "groups_changed"
    assert choose_all(api, "series", "latest")["changed"] == 2
    p = call(api, "plan_create", levels=["@work"])
    assert p["items"] == {"place": 3, "leave": 3, "dup_copy": 0}
    placed = api.ctx.conn.execute("SELECT node_id,dest_name FROM plan_items WHERE plan_id=? AND action='place'",
                                  (p["id"],)).fetchall()
    assert len({r["node_id"] for r in placed}) == 1 and all(r["dest_name"].endswith("_v2.txt") for r in placed)
    assert len(list(root.rglob("*.txt"))) == 6


def test_three_explicit_fields_and_different_table_orientations(desk):
    api, root = desk
    for n, name in enumerate(("大山", "中島", "新田"), 1):
        write(root, f"書類/{name}.txt", f"申請者：{name}\n部署名：設計{n}課\n作業番号：{100+n}\n")
        write(root, f"表/{name}一覧.csv", f"氏名,部門,作業番号\n{name},営業部,{n+10}\n")
        write(root, f"表/{name}個票.csv", f"氏名,{name}\n部門,営業部\n作業番号,{n+10}\n")
    scan(api, root)
    groups = call(api, "group_list", kind="template")
    assert sorted(g["file_count"] for g in groups["items"]) == [3, 3, 3]
    for g in groups["items"]:
        members = call(api, "group_detail", id=g["id"])["members"]
        assert len({m["name"][-6:] if m["ext"].endswith("csv") else "txt" for m in members}) == 1


@pytest.mark.parametrize("word", ["version", "revision", "バージョン", "第"])
def test_numeric_version_markers_order_ten_after_two(desk, word):
    api, root = desk
    for i in [10, 2]:
        name = f"展示会出展計画_{word}{i}" + ("版" if word == "第" else "") + ".txt"
        write(root, name, BODY + f"予算は{i}万円です。")
    scan(api, root)
    g = group(api, "series")
    assert "10" in g["output"]["latest_path"]
    choose(api, g, "latest")
    assert call(api, "group_summary")["output_estimate"] == 1


def test_variable_heading_and_long_values_but_different_uses(desk):
    api, root = desk
    for title in ("入館申込書", "備品申請書"):
        for i, company in enumerate(("北町商会", "海辺印刷", "南山物流")):
            write(root, f"保存先{i}/{company}_{title}.txt", f"訪問先 {company}\n{title}\n"
                  f"担当者：{company}総務部\n施設名：{company}\n手配日：2025/01/0{i+1}\n"
                  f"作業内容：{'施設の準備と展示物の設置を行います。' * (1+i*3)}\n")
    scan(api, root)
    groups = call(api, "group_list", kind="template")
    assert groups["total"] == 2
    for g in groups["items"]:
        d = call(api, "group_detail", id=g["id"])
        assert d["evidence"]["same_layout"] and g["file_count"] == 3
        assert len({m["name"].split("_")[-1] for m in d["members"]}) == 1
    assert not call(api, "group_list", kind="series")["total"]


def test_many_filled_tables_across_directories(desk):
    api, root = desk
    for i in range(100):
        write(root, f"保存先{i}/注文票_{i+60000}.csv",
              f"発送日,注文番号,取引先,数量,納期\n2025/11/01,{i+60000},製作所{i},{3*i+1},2025/12/03")
    scan(api, root)
    s = call(api, "group_summary")
    assert s["kinds"]["template"]["groups"] == 1 and s["kinds"]["template"]["files"] == 100
    assert s["output_estimate"] == 100 and s["output"]["series"]["eligible"] == 0
    plan = call(api, "plan_create", levels=["@work"])
    assert plan["items"]["place"] == 100
    nodes = api.ctx.conn.execute("SELECT DISTINCT node_id FROM plan_items WHERE plan_id=?", (plan["id"],))
    assert len(list(nodes)) == 1
