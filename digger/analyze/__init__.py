"""まとまりの判定（設計 4 章・4.5・旧 8・9 章）：特徴、版違い・同じ番号・名称を持つ資料・同一様式・名前の語、命名、修正、ルール、再分析と差分。

入口：pipeline.run（分析ジョブ）、api.py（画面の API とジョブの登録）、cli.py（analyze / export-pred / groups）。
学習済みモデルは使わない（第 21 回に学習の経路を外した）。原本は読まない（台帳の files・extracts・rules・overrides だけ）。
"""
