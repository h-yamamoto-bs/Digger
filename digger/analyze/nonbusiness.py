"""業務の資料でないもの（ソースコード、依存パッケージ、版管理、ビルド成果物、素材集、システムのファイル）の判定。

フォルダ単位で決める（「このフォルダ以下 15,196 件は開発用」）。判定したファイルは、まとまり・候補・タグの対象から外し、
ファセット `system` に理由を書く。名前と拡張子とフォルダの構成だけを見る（本文は読まない。速い）。

- 名前で決まるフォルダ：node_modules、site-packages、.git、__pycache__、.venv など（その下は全部）。
- 開発のフォルダ：package.json、pyproject.toml、.git などの印を直下に持つフォルダ。その下のソースコード・設定・
  開発用の文書（.md など）は開発用。ただし、その下でも Office 文書・PDF が過半のフォルダ（資料の置き場）は外さない。
- ソースコード・設定・ビルド成果物の拡張子のファイルは、どこにあっても開発用。
- 素材集：小さな画像（中央値 32KB 未満）が 20 件以上で、画像が 8 割以上のフォルダ。
"""
from __future__ import annotations

import posixpath
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Iterable

# フォルダ名 → 理由
DIR_REASON: dict[str, str] = {}
for _n in ("node_modules", "bower_components", "jspm_packages", "site-packages", "dist-packages", "vendor",
           "Pods", "Carthage", ".bundle", ".gradle", ".m2", ".nuget", "packages"):
    DIR_REASON[_n.lower()] = "package"
for _n in (".git", ".svn", ".hg", ".bzr"):
    DIR_REASON[_n] = "vcs"
for _n in ("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", ".cache", ".parcel-cache",
           ".turbo", ".eslintcache", ".sass-cache", ".next", ".nuxt", ".svelte-kit", ".angular", ".expo",
           ".vercel", ".netlify", ".serverless", ".terraform", ".idea", ".vscode", ".vs", ".playwright-mcp",
           ".ipynb_checkpoints", "coverage", ".nyc_output", "htmlcov"):
    DIR_REASON[_n.lower()] = "cache"
for _n in (".venv", "venv", "env", ".env", "virtualenv", ".conda", "conda-meta"):
    DIR_REASON[_n] = "env"
for _n in ("dist", "build", "out", "target", "bin", "obj", "release", "debug", ".output", "storybook-static",
           "DerivedData", "cmake-build-debug", "cmake-build-release"):
    DIR_REASON[_n.lower()] = "build"
# 名前だけでは決めず、開発のフォルダの中にあるときだけ外すもの（「build」「dist」は業務の言葉でも使われうる）
_ONLY_IN_PROJECT = {"dist", "build", "out", "target", "bin", "obj", "release", "debug", "vendor", "packages",
                    "env", ".env", "coverage"}

# 開発のフォルダの印（直下にあれば、そのフォルダは開発のもの）
PROJECT_MARKERS = {"package.json", "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "cargo.toml",
                   "go.mod", "pom.xml", "build.gradle", "build.gradle.kts", "gemfile", "composer.json",
                   "cmakelists.txt", "makefile", "tsconfig.json", "vite.config.ts", "vite.config.js",
                   "next.config.js", "next.config.mjs", "pubspec.yaml", "podfile", "package.swift", ".gitignore",
                   "pnpm-lock.yaml", "yarn.lock", "package-lock.json", "poetry.lock", "pipfile", "dockerfile",
                   "docker-compose.yml", "manage.py", "angular.json"}

CODE_EXTS = {
    "py", "pyc", "pyo", "pyd", "pyi", "pyx", "pxd", "ipynb", "js", "mjs", "cjs", "jsx", "ts", "mts", "cts", "tsx",
    "map", "vue", "svelte", "java", "class", "jar", "kt", "kts", "scala", "groovy", "c", "h", "cc", "cpp", "cxx",
    "hpp", "hh", "m", "mm", "swift", "go", "rs", "rb", "php", "pl", "pm", "lua", "r", "jl", "dart", "cs", "fs",
    "vb", "f", "f90", "f95", "for", "asm", "s", "sh", "bash", "zsh", "fish", "ps1", "psm1", "bat", "cmd",
    "sql", "graphql", "gql", "proto", "thrift", "wasm", "o", "a", "so", "dylib", "dll", "lib", "exe", "obj",
    "node", "whl", "egg", "gem", "lock", "toml", "yaml", "yml", "ini", "cfg", "conf", "properties", "env",
    "json", "jsonc", "json5", "xml", "xsd", "xsl", "plist", "gradle", "cmake", "mk", "make", "dockerfile",
    "css", "scss", "sass", "less", "styl", "html", "htm", "ejs", "hbs", "pug", "jinja", "j2", "twig",
    "snap", "patch", "diff", "tsbuildinfo", "typed", "d", "pdb", "ilk", "exp", "def", "tlog", "nupkg", "pkl",
    "pickle", "npy", "npz", "h5", "onnx", "pt", "pth", "ckpt", "safetensors", "parquet", "arrow", "feather",
    "log", "sqlite", "sqlite3", "db", "db-wal", "db-shm", "sqlite-wal", "sqlite-shm", "lockb", "editorconfig",
    "gitignore", "gitattributes", "gitmodules", "npmrc", "nvmrc", "prettierrc", "eslintrc", "babelrc",
    "browserslistrc", "license", "rst", "pem", "crt", "woff", "woff2", "ttf", "otf", "eot",
}
# 業務の資料にも出てくる拡張子（e-Tax の XML、保存した Web ページ、機器のログ、設定表など）。
# 開発のフォルダの中か、ソースコードが過半のフォルダの中にあるときだけ開発用に数える
WEAK_CODE_EXTS = {"json", "xml", "html", "htm", "log", "ini", "cfg", "conf", "yaml", "yml", "toml", "properties",
                  "plist", "css", "sql", "sh", "bat", "cmd", "ps1", "xsd", "xsl", "license", "rst", "db", "sqlite",
                  "sqlite3", "db-wal", "db-shm", "sqlite-wal", "sqlite-shm", "pem", "crt", "env", "diff", "patch"}
# 開発のフォルダの中なら開発用に数える文書の拡張子（README、設計メモなど）
DEV_TEXT_EXTS = {"md", "markdown", "txt", "rst", "adoc", "csv", "tsv", "svg", "png", "jpg", "jpeg", "gif", "webp",
                 "ico", "icns", "bmp", ""}
# 業務の資料らしい拡張子（開発のフォルダの中でも、これが過半のフォルダは外さない）
DOC_EXTS = {"pdf", "doc", "docx", "docm", "xls", "xlsx", "xlsm", "ppt", "pptx", "pptm", "rtf", "odt", "ods", "odp",
            "msg", "eml", "jtd", "hwp"}
IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "webp", "svg", "ico", "icns", "bmp", "tif", "tiff", "heic", "avif"}

LABEL = {"package": "外から入れた部品（開発用）", "vcs": "変更の履歴の記録（開発用）", "cache": "作業の一時ファイル（開発用）",
         "env": "開発の環境（開発用）", "build": "作った結果のファイル（開発用）", "code": "プログラム・設定（開発用）",
         "devdoc": "開発のフォルダの中のメモ・素材（開発用）", "asset": "画像の素材集"}


@dataclass
class Verdict:
    reason: str          # LABEL のキー
    root: str            # 判定の元になったフォルダ（相対パス。空は対象のフォルダ）
    score: float


def _ext(name: str) -> str:
    low = name.lower()
    if low in PROJECT_MARKERS or low.startswith("."):
        base = low.lstrip(".")
        return base if base in CODE_EXTS else ("dockerfile" if low == "dockerfile" else "")
    return posixpath.splitext(low)[1].lstrip(".")


def classify(files: Iterable[tuple[int, str, int]]) -> dict[int, Verdict]:
    """files：(file_id, rel_path, size)。業務の資料でないと判定したファイル → 判定。"""
    items = list(files)
    children: dict[str, list[tuple[int, str, int]]] = defaultdict(list)   # フォルダ → 直下のファイル
    names_in: dict[str, set[str]] = defaultdict(set)
    for fid, rel, size in items:
        d, _, name = rel.rpartition("/")
        children[d].append((fid, name, size))
        names_in[d].add(name.lower())
    # 開発のフォルダ（印を直下に持つ）
    projects = {d for d, names in names_in.items() if names & PROJECT_MARKERS}
    # .git フォルダを持つフォルダも開発のフォルダ
    for fid, rel, _ in items:
        parts = rel.split("/")
        for i, p in enumerate(parts[:-1]):
            if p == ".git":
                projects.add("/".join(parts[:i]))
                break
    # 資料の置き場（Office 文書・PDF が過半の、直下に 2 件以上あるフォルダ）
    doc_dirs: set[str] = set()
    for d, ch in children.items():
        n_doc = sum(1 for _f, n, _s in ch if _ext(n) in DOC_EXTS)
        if n_doc >= 2 and n_doc * 2 >= len(ch):
            doc_dirs.add(d)
    # ソースコードが過半のフォルダ
    code_dirs: set[str] = set()
    for d, ch in children.items():
        n_code = sum(1 for _f, n, _s in ch if _ext(n) in CODE_EXTS and _ext(n) not in WEAK_CODE_EXTS)
        if n_code >= 2 and n_code * 2 >= len(ch):
            code_dirs.add(d)
    # 素材集
    asset_dirs: set[str] = set()
    for d, ch in children.items():
        imgs = sorted(s for _f, n, s in ch if _ext(n) in IMAGE_EXTS)
        if len(imgs) >= 20 and len(imgs) >= 0.8 * len(ch) and imgs[len(imgs) // 2] < 32 * 1024:
            asset_dirs.add(d)

    def project_of(parts: list[str]) -> str | None:
        for i in range(len(parts), -1, -1):
            d = "/".join(parts[:i])
            if d in projects:
                return d
        return None

    out: dict[int, Verdict] = {}
    for fid, rel, _size in items:
        parts = rel.split("/")
        dirs = parts[:-1]
        name = parts[-1]
        proj = project_of(dirs)
        v: Verdict | None = None
        for i, p in enumerate(dirs):
            r = DIR_REASON.get(p.lower()) or DIR_REASON.get(p)
            if r is None:
                continue
            if p.lower() in _ONLY_IN_PROJECT:
                # 開発のフォルダの中（そのフォルダ自身か、その下）にあるときだけ
                here = "/".join(dirs[:i])
                if proj is None or not (here == proj or here.startswith(proj + "/") or proj == ""):
                    continue
            v = Verdict(r, "/".join(dirs[:i + 1]), 1.0)
            break
        ext = _ext(name)
        d = "/".join(dirs)
        if v is None and ext in CODE_EXTS:
            if ext not in WEAK_CODE_EXTS:
                v = Verdict("code", proj if proj is not None else d, 0.9)
            elif proj is not None or d in code_dirs:
                v = Verdict("code", proj if proj is not None else d, 0.8)
        if v is None and proj is not None and ext in DEV_TEXT_EXTS:
            # 開発のフォルダの中のメモ・画像。資料の置き場の中のものは外さない
            if not any("/".join(dirs[:j]) in doc_dirs for j in range(len(dirs), len(proj.split("/")) - 1, -1)):
                v = Verdict("devdoc", proj, 0.7)
        if v is None and d in asset_dirs:
            v = Verdict("asset", d, 0.8)
        if v is not None:
            out[fid] = v
    return out


def folder_summary(verdicts: dict[int, Verdict]) -> list[tuple[str, str, int]]:
    """（フォルダ, 理由, 件数）の多い順。「このフォルダ以下 N 件は開発用」の表示に使う。"""
    c: Counter[tuple[str, str]] = Counter((v.root, v.reason) for v in verdicts.values())
    return [(root, reason, n) for (root, reason), n in c.most_common()]
