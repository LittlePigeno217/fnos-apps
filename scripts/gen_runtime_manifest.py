#!/usr/bin/env python3
"""生成/校验 runtime-manifest.json：统一热更新清单生成器（--app 参数化，单一事实源）。

用法：
  python3 scripts/gen_runtime_manifest.py --app <slug> [--check|--bump|[VERSION]]

  --app <slug>   应用 slug（apps/<slug>/）；必填
  （无版本参数） 用 apps/<slug>/VERSION 重新生成清单（构建流程/构建后重生成）
  --bump         已停用：版本由 apps/<slug>/VERSION 单一事实源维护，保留参数仅为兼容旧命令
  <VERSION>      显式版本（写入 VERSION 并同步源码字面量）
  --check        仅校验本地清单与仓库一致（CI/发布前）

输出：apps/<slug>/runtime-manifest.json

规范约定（与 server/hotfix.js 的 rawRel 映射保持同源，本脚本内含双向校验）：
  - 清单 rel 使用「安装相对路径」：server/*、www/*
  - 仓库路径 = apps/<slug>/fnos/app/{server|ui}/*，由 rawRel 反向推导
  - 自动发现：server/*.js（排除 package.json）+ app/ui/*（全部），新增运行时文件无需改脚本

可选发现策略：apps/<slug>/runtime-files.json
  - 存在则该应用按策略递归发现文件；不存在则完全走上面的旧逻辑（行为不变）。
  - 结构：{"server": {...}, "ui": {...}}，每个块支持：
      recursive  bool    是否递归子目录（默认 false = 只看顶层，与旧逻辑一致）
      include    [glob]  命中即收录；为空/缺省表示全部收录
      exclude    [glob]  命中即排除；优先于 include
  - 匹配规则（可预测、无隐式行为）：每个 glob 同时匹配「文件名」和「相对扫描根的
    posix 路径」（如 assets/index-abc.js）；大小写敏感。
  - 目录剪枝：exclude 中形如 "dir/*" 的 glob，去掉尾部 "/*" 后若命中目录名或目录相对
    路径，则该目录整棵跳过（例："__pycache__/*" 剪掉 __pycache__ 目录）。
  - 某一块缺省时，该块回落旧逻辑。
  - 子目录会映射到安装路径的子目录：app/ui/assets/x.js → www/assets/x.js，
    app/server/a/b.py → server/a/b.py（与 hotfix.js rawRel 反向一致）。

应用私有常量全部由 slug 推导：
  ROOT          = apps/<slug>/fnos
  MANIFEST_PATH = apps/<slug>/runtime-manifest.json
  VERSION_FILE  = apps/<slug>/VERSION
  VERSION_ENV   = <SLUG_UPPER>_VERSION（如 P115ASSISTANT_VERSION / CHECKIN_VERSION）
                  （update.js 中 `process.env.<VERSION_ENV> || "<功能版本>"`）
"""
import argparse
import datetime
import fnmatch
import subprocess
import hashlib
import json
import os
import re
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

RUNTIME_ROOTS = [
    ("app/server", "server", {"package.json"}),
    ("app/ui", "www", set()),
]

POLICY_FILE = "runtime-files.json"

# 策略文件中的块名（与安装前缀 server/www 不同，单独映射）
POLICY_KEYS = {"app/server": "server", "app/ui": "ui"}


def slug_to_env(slug: str) -> str:
    return slug.upper().replace("-", "_") + "_VERSION"


def app_paths(slug: str):
    """由 slug 推导应用私有路径。"""
    base = os.path.join(REPO_ROOT, "apps", slug)
    return {
        "ROOT": os.path.join(base, "fnos"),
        "MANIFEST_PATH": os.path.join(base, "runtime-manifest.json"),
        "VERSION_FILE": os.path.join(base, "VERSION"),
    }


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sync_source_literals(version, slug, version_env):
    """同步 store.js / update.js 的功能版本字面量到指定版本（bump/显式版本时调用）。"""
    root = app_paths(slug)["ROOT"]
    targets = [
        ("app/server/store.js", re.compile(r'version: "[0-9.]*"'), f'version: "{version}"'),
        (
            "app/server/update.js",
            re.compile(rf'(const CURRENT_VERSION = process\.env\.{version_env} \|\| )"[0-9.]*"'),
            rf'\g<1>"{version}"',
        ),
        (
            "app/ui/index.html",
            re.compile(r'id="appVersion">v[0-9.]*</span>'),
            f'id="appVersion">v{version}</span>',
        ),
        # Python 后端应用（如 avhelper）：VERSION = "x.y.z"；文件不存在则跳过，不影响旧应用
        ("app/server/version.py", re.compile(r'VERSION = "[0-9.]*"'), f'VERSION = "{version}"'),
    ]
    for rel, rule, repl in targets:
        fp = os.path.join(root, rel)
        if not os.path.isfile(fp):
            continue
        with open(fp, encoding="utf-8") as f:
            content = f.read()
        with open(fp, "w", encoding="utf-8") as f:
            f.write(rule.sub(repl, content))


def repo_to_install(rel):
    """仓库相对 rel → 安装相对 rel（与 hotfix.js rawRel 反向同源）。"""
    if rel.startswith("app/server/"):
        return "server/" + rel[len("app/server/"):]
    if rel.startswith("app/ui/"):
        return "www/" + rel[len("app/ui/"):]
    return None


def install_to_repo(rel):
    """安装相对 rel → 仓库相对 rel（与 hotfix.js rawRel 同向同源）。"""
    if rel.startswith("server/"):
        return "app/server/" + rel[len("server/"):]
    if rel.startswith("www/"):
        return "app/ui/" + rel[len("www/"):]
    return None


def discover_files(root):
    """自动发现应热更的仓库文件（rel 为仓库相对路径）。"""
    found = []
    for sub, _, exclude in RUNTIME_ROOTS:
        base = os.path.join(root, sub)
        for name in sorted(os.listdir(base)):
            if name in exclude:
                continue
            p = os.path.join(base, name)
            if os.path.isfile(p):
                found.append(f"{sub}/{name}")
    return found


def load_policy(slug):
    """读取可选的 apps/<slug>/runtime-files.json；不存在/为空返回 None（走旧逻辑）。"""
    fp = os.path.join(REPO_ROOT, "apps", slug, POLICY_FILE)
    if not os.path.isfile(fp):
        return None
    with open(fp, encoding="utf-8") as f:
        policy = json.load(f)
    return policy if isinstance(policy, dict) and policy else None


def _glob_hits(pattern, name, rel):
    """glob 同时匹配文件名与相对扫描根的 posix 路径（大小写敏感）。"""
    return fnmatch.fnmatchcase(name, pattern) or fnmatch.fnmatchcase(rel, pattern)


def _dir_pruned(dir_name, dir_rel, exclude):
    """exclude 中 "dir/*" 形式在去掉尾部 "/*" 后命中目录名或目录相对路径时，剪掉整棵子树。"""
    for pattern in exclude:
        if pattern.endswith("/*"):
            prefix = pattern[:-2]
            if fnmatch.fnmatchcase(dir_name, prefix) or fnmatch.fnmatchcase(dir_rel, prefix):
                return True
    return False


def discover_with_policy(root, block):
    """按单个策略块递归发现文件，返回相对 app/server|app/ui 的 posix 相对路径列表。"""
    recursive = bool(block.get("recursive", False))
    include = list(block.get("include") or [])
    exclude = list(block.get("exclude") or [])

    def keep(name, rel):
        if any(_glob_hits(p, name, rel) for p in exclude):
            return False
        return not include or any(_glob_hits(p, name, rel) for p in include)

    found = []
    if recursive:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            rel_dir = os.path.relpath(dirpath, root).replace(os.sep, "/")
            rel_dir = "" if rel_dir == "." else rel_dir
            dirnames[:] = [
                d for d in dirnames
                if not _dir_pruned(d, f"{rel_dir}/{d}" if rel_dir else d, exclude)
            ]
            for name in sorted(filenames):
                rel = f"{rel_dir}/{name}" if rel_dir else name
                if keep(name, rel):
                    found.append(rel)
    else:
        for name in sorted(os.listdir(root)):
            p = os.path.join(root, name)
            if os.path.isfile(p) and keep(name, name):
                found.append(name)
    return found


def discover_files_with_policy(root, policy):
    """策略发现：按 RUNTIME_ROOTS 顺序，各块独立，缺省块回落旧逻辑。返回仓库相对路径。"""
    found = []
    for sub, _, legacy_exclude in RUNTIME_ROOTS:
        base = os.path.join(root, sub)
        block = policy.get(POLICY_KEYS[sub])
        if isinstance(block, dict):
            rels = discover_with_policy(base, block)
        else:
            rels = [
                name for name in sorted(os.listdir(base))
                if name not in legacy_exclude and os.path.isfile(os.path.join(base, name))
            ]
        found.extend(f"{sub}/{rel}" for rel in rels)
    return found


def git_commit_sha():
    """当前提交短号（构建时自动取，取不到就写 unknown）。"""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            capture_output=True,
            text=True,
            timeout=10,
        )
        sha = (out.stdout or "").strip()
        return sha or "unknown"
    except Exception:
        return "unknown"


def build_manifest(version, slug):
    root = app_paths(slug)["ROOT"]
    policy = load_policy(slug)
    repo_files = discover_files_with_policy(root, policy) if policy else discover_files(root)
    files = {}
    missing = []
    for repo_rel in repo_files:
        install_rel = repo_to_install(repo_rel)
        if install_rel is None:
            missing.append(repo_rel)
            continue
        p = os.path.join(root, repo_rel)
        files[install_rel] = {
            "sha256": sha256_file(p),
            "size": os.path.getsize(p),
        }
    if missing:
        print(f"警告：无法映射的仓库文件：{', '.join(missing)}")
    return {
        "version": version,
        "commit": git_commit_sha(),
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": files,
    }


def load_version(slug):
    """功能版本单一事实源：apps/<slug>/VERSION 文件；缺失时回落 dev。"""
    version_file = app_paths(slug)["VERSION_FILE"]
    try:
        with open(version_file, encoding="utf-8") as f:
            v = f.read().strip()
        return v if v else "dev"
    except FileNotFoundError:
        return "dev"


def validate_version_line(v):
    """版本线校验（addVersionLine 语义）：版本必须为 x.y.z，且每段 0-9；
    patch 达 9 进位 minor、minor 达 9 进位 major——永不出现 .10+。
    合法返回 None，非法返回错误字符串。显式 --version / --check 均走此校验，
    防止绕过 bump_version 直接写 1.2.10 之类的越线版本。"""
    s = str(v).strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", s):
        return f"版本格式非法（应为 x.y.z）：{v}"
    parts = [int(x) for x in s.split(".")]
    if any(x > 9 for x in parts):
        return f"版本线违规（任一段不得 ≥10，patch 达 9 应进位 minor）：{v}"
    return None


def bump_version(v):
    """补丁号递增（功能热更发布用），遵守项目版本线：永不出现 .10+，
    1.0.9 的下个版本跳 1.1.0（patch 达 9 进位 minor；minor 达 9 进位 major）。
    1.0.0 → 1.0.1 → … → 1.0.9 → 1.1.0 → … → 1.9.9 → 2.0.0"""
    parts = [int(x) for x in str(v).split(".")]
    if len(parts) < 3:
        parts += [0] * (3 - len(parts))
    parts[2] += 1
    if parts[2] >= 10:
        parts[2] = 0
        parts[1] += 1
    if parts[1] >= 10:
        parts[1] = 0
        parts[0] += 1
    return ".".join(str(x) for x in parts)


def write_version(slug, v):
    with open(app_paths(slug)["VERSION_FILE"], "w", encoding="utf-8") as f:
        f.write(v + "\n")


def verify_manifest(expected, slug):
    """校验本地清单与仓库现状一致（CI/发布前调用）。返回错误列表。"""
    manifest_path = app_paths(slug)["MANIFEST_PATH"]
    errors = []
    if not os.path.isfile(manifest_path):
        return [f"缺少 runtime-manifest.json（先运行 python3 scripts/gen_runtime_manifest.py --app {slug} <VERSION>）"]
    with open(manifest_path, encoding="utf-8") as f:
        m = json.load(f)
    exp_files = expected["files"]
    cur_files = m.get("files", {})
    for rel, info in exp_files.items():
        if rel not in cur_files:
            errors.append(f"清单缺少文件：{rel}（仓库已存在，未生成？）")
        elif cur_files[rel].get("sha256") != info["sha256"]:
            errors.append(f"清单过期：{rel}（sha256 与仓库不一致）")
    for rel in cur_files:
        if rel not in exp_files:
            errors.append(f"清单多余文件：{rel}（仓库已移除/不再属于运行时？）")
        else:
            repo_rel = install_to_repo(rel)
            if repo_rel is None:
                errors.append(f"清单非法路径（不在 server/ www/ 白名单）：{rel}")
            elif not os.path.isfile(os.path.join(app_paths(slug)["ROOT"], repo_rel)):
                errors.append(f"清单指向仓库不存在文件：{rel} → {repo_rel}")
    return errors


def main():
    parser = argparse.ArgumentParser(
        description="生成/校验 runtime-manifest.json（统一热更清单生成器）")
    parser.add_argument("--app", required=True, help="应用 slug（apps/<slug>/）")
    parser.add_argument("--check", action="store_true", help="仅校验清单与 VERSION 及仓库一致")
    parser.add_argument(
        "--bump",
        action="store_true",
        help="已停用，版本由 VERSION 单一事实源维护（保留仅为兼容旧命令）",
    )
    parser.add_argument("version", nargs="?", default=None, help="显式版本（写入 VERSION 并同步源码字面量）")
    args = parser.parse_args()

    slug = args.app
    paths = app_paths(slug)
    if not os.path.isdir(paths["ROOT"]):
        print(f"❌ 应用目录不存在：apps/{slug}/fnos")
        sys.exit(1)

    version_env = slug_to_env(slug)

    if args.check:
        expected = build_manifest("check", slug)
        errors = verify_manifest(expected, slug)
        manifest_path = paths["MANIFEST_PATH"]
        cur = json.load(open(manifest_path, encoding="utf-8")) if os.path.isfile(manifest_path) else {}
        declared = cur.get("version")
        for v in [declared, load_version(slug)]:
            if v:
                verr = validate_version_line(v)
                if verr:
                    errors.append(verr)
        if declared and declared != load_version(slug):
            errors.append(f"版本不一致：VERSION={load_version(slug)} ≠ manifest={declared}（发布前运行 --bump）")
        if errors:
            print("❌ 清单校验失败：")
            for e in errors:
                print("  - " + e)
            sys.exit(1)
        print("✅ runtime-manifest.json 与仓库一致（{} 个文件，版本{}）".format(len(expected["files"]), declared))
        return

    # 版本来源：--bump 递增 VERSION → 显式 VERSION → VERSION 文件
    if args.bump:
        # 版本已冻结：普通改动不再升版本，版本号只在功能节点手动指定
        version = load_version(slug)
        print(f"--bump 已停用，版本由 VERSION 单一事实源维护：保持 {version}（确需改版本请显式传版本号）")
    elif args.version:
        version = args.version
        verr = validate_version_line(version)
        if verr:
            print(f"❌ {verr}")
            sys.exit(1)
        write_version(slug, version)
        sync_source_literals(version, slug, version_env)
    else:
        version = load_version(slug)
        verr = validate_version_line(version)
        if verr:
            print(f"❌ {verr}")
            sys.exit(1)

    manifest = build_manifest(version, slug)
    errors = []
    if os.path.isfile(paths["MANIFEST_PATH"]):
        errors = verify_manifest(manifest, slug)
    with open(paths["MANIFEST_PATH"], "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
        f.write("\n")
    ok = "（与仓库一致 ✅）" if not errors else f"（校验提示 {len(errors)} 项，见下）"
    print(f"已生成 {paths['MANIFEST_PATH']}（{manifest['version']}，{len(manifest['files'])} 文件）{ok}")
    for e in errors:
        print("  - " + e)


if __name__ == "__main__":
    main()