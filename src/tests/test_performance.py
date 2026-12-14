"""操作の高速化で、集計内容・比較対象・調査の境界を変えないための回帰試験。"""
from array import array
from contextlib import closing
import json
import random
import sqlite3

from digger.analyze import overrides, similarity
from digger.analyze.normalize import nfkc
from digger.api import Api
from digger.cli_support import run_job
from digger.jobs import Progress
from digger.ledger import db
from digger.plan import preview, store


def test_bottom_k_filter_matches_full_union():
    # 短い本文・同じ本文・頻出項目・ちょうど境界のときも元の推定値との比較に一致する。
    rng = random.Random(182)
    for k in (1, 4, 13, 64):
        sketches = {i: array("I", sorted(rng.sample(range(2 * k), rng.randint(0, k)))) for i in range(30)}
        sketches[30] = sketches[31] = array("I", range(k))
        for cap in (9, 300):
            scores = {(a, b): similarity.sketch_jaccard(sketches[a], sketches[b], k)
                      for a, b, _ in similarity.sketch_pairs(sketches, 1, cap)}
            for threshold in (0.0, 0.24, 1 / 3, 0.5, 7 / 13, 1.0):
                expected = [pair for pair, score in scores.items() if score >= threshold]
                assert list(similarity.similar_sketches(sketches, 1, cap, k, threshold)) == expected


def test_shingle_cache_fallback_and_eviction():
    def load(fid):
        return {fid, 0xFFFFFFFF}

    cache = similarity.ShingleCache(load, capacity=16, max_shingles=1000)
    for i in range(100):
        cache.remember(i, load(i))
    for i in range(100):
        assert cache.get(i) == load(i)
    assert 0 < cache.loads < 100
    previous = cache.loads
    assert cache.get(0) == load(0)
    assert cache.get(99) == load(99)
    assert cache.loads == previous


def test_contiguous_long_vowels_and_separators():
    assert nfkc("ーｰＡＢ－Ｃ～ｶﾅｰｰー/あーー/漢ーー/ー") == "--AB-C~カナーーー/あーー/漢--/-"
    assert nfkc("資料〜長音—キャリアーｰ") == "資料~長音-キャリアーー"


def test_session_scope_and_combined_summary(tmp_path, monkeypatch):
    monkeypatch.setenv("DIGGER_HOME", str(tmp_path / "home"))
    api = Api()

    def call(method, **params):
        result = api.call(method, params)
        assert result["ok"], result
        return result["data"]

    try:
        assert call("session_list", current_only=True)["items"] == []
        for name in ("甲", "乙"):
            target = tmp_path / name
            target.mkdir()
            call("session_create", root=str(target))
        (target / "空").mkdir()
        (target / "親" / "子").mkdir(parents=True)
        for name in ("資料原本", "資料写し"):
            (target / (name + ".txt")).write_text("会場の予約と日程、備品の一覧" * 20, encoding="utf-8")
        for kind in ("scan", "analyze"):
            run_job(api.ctx, kind, {}, Progress())
        inventory = call("inventory_summary")
        assert inventory["totals"]["empty_folder_count"] == 2
        combined = call("group_summary", include_inventory=True)
        assert combined.pop("inventory") == inventory
        assert combined == call("group_summary")
        assert combined["kinds"]["dup"]["files"] == 2

        opened = []
        connect = sqlite3.connect

        def record(*args, **kwargs):
            opened.append(args[0])
            return connect(*args, **kwargs)

        monkeypatch.setattr(sqlite3, "connect", record)
        current = call("session_list", current_only=True)
        assert len(opened) == 1
        assert [row["id"] for row in current["items"]] == [current["current"]]
        assert call("session_list")["total"] == 2
        assert len(opened) == 3
    finally:
        api.ctx.close()


def test_plan_summary_preserves_details_and_destination_order():
    with closing(db.connect(":memory:")) as c:
        c.executescript(db.SCHEMA_PATH.read_text(encoding="utf-8"))
        opts = {"notes": ["残す"], "tags": {"texts": ["重要"], "of": {"2": [0]}},
                "why_here": {"texts": ["案件が同じ"], "of": {"2": 0}},
                "unsure": {"2": "要確認"}, "records": {}}
        c.execute("INSERT INTO plans(id, options_json) VALUES(1, ?), (2, 'broken')", (json.dumps(opts),))
        c.execute("INSERT INTO plan_nodes(id, plan_id, rel_path) VALUES(1,1,'B'), (2,1,'A'), (3,2,'A')")
        c.executemany("INSERT INTO files(id, name, rel_path, state) VALUES(?,?,?,'verified')",
                      [(i, str(i), str(i)) for i in range(1, 7)])
        c.executemany("INSERT INTO plan_items VALUES(?,?,?,?,?, 'auto')", [
            (1, 1, 1, "a", "place"), (1, 2, 2, "b", "place"), (1, 3, 2, "b", "place"),
            (1, 4, 2, "a", "place"), (1, 5, 2, "a", "leave"), (2, 5, 3, "z", "place"),
            (1, 6, 99, "a", "place"), (1, 99, 2, "a", "place"),
        ])
        assert json.loads(store.get_plan(c, 1, brief=True)["options_json"]) == {"notes": ["残す"]}
        assert json.loads(store.get_plan(c, 2, brief=True)["options_json"]) == {}
        assert json.loads(store.get_plan(c, 1)["options_json"]) == opts
        pages = [preview.destinations(c, 1, None, False, "", "all", "dest", off, 2) for off in (0, 2, 4)]
        assert [p["total"] for p in pages] == [4, 4, 4]
        assert [it["file_id"] for p in pages for it in p["items"]] == [4, 2, 3, 1]
        item = pages[0]["items"][1]
        assert item["tags"] == ["重要"] and item["why_here"] == "案件が同じ"


def test_override_names_and_paths_use_current_files_only():
    with closing(db.connect(":memory:")) as c:
        c.executescript(db.SCHEMA_PATH.read_text(encoding="utf-8"))
        db.set_meta(c, "scan_generation", 2)
        c.execute("INSERT INTO groups(kind, gkey, auto_name, user_name) VALUES('series','g','自動','手動')")
        c.execute("INSERT INTO files(file_key, rel_path, seen_gen) VALUES('k','a',2),('k','b',2),('k','c',1)")
        c.execute("""INSERT INTO overrides(kind, gkey, file_key, active) VALUES
                     ('series','g','k',1), ('case','gone','old',1), ('series','g',NULL,0)""")
        rows = overrides.listing(c)
        assert [r["file_path"] for r in rows] == [None, None, "b"]
        assert [r["group_name"] for r in rows] == ["手動", None, "手動"]
        assert overrides.listing(c, include_inactive=False, kind="series") == [rows[-1]]
