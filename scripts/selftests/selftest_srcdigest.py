"""srcDigest 的回归测试。

背景：`codeRev`（git HEAD）代表不了「进程到底加载了什么代码」——启动时若
工作区有未提交改动，进程加载的是 HEAD + 改动，而 commit 间 diff 是空的，
会把「没换血」判成「等价」。910fbbd 改成对 `src/` 内容做摘要，两侧各实现
一份（进程端 `src/server.py`，审计端 `scripts/session_census.py`）。

这个脚本锁住四件事：
  1. 两份实现对同一目录必须算出同一个摘要（否则 census 永远报红）；
  2. 新增/修改任意文件都要改变摘要（含非 .py——声称是「任何 src/ 改动」）；
  3. 缓存与备份（__pycache__ / *.pyc / *.bak*）不参与，否则制造噪声；
  4. 目录不存在返回 "?"，不能伪装成「摘要不一致」让人误以为要换血。

跑法：
    .venv\\Scripts\\python.exe scripts\\selftest_srcdigest.py
"""
from __future__ import annotations

import ast
import hashlib
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print("  ✓", name)
    else:
        FAIL += 1
        print("  ✗", name, "|", detail)


def _server_digest_fn():
    """从 server.py 单独提取 `_src_digest`，不执行模块级启动代码。"""
    src = (ROOT / "src" / "server.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in tree.body
              if isinstance(n, ast.FunctionDef) and n.name == "_src_digest")
    ns = {
        "Path": Path,
        "hashlib": hashlib,
        "__file__": str(ROOT / "src" / "server.py"),
    }
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "<server>", "exec"), ns)
    return ns["_src_digest"]


def main() -> int:
    print("\n== srcDigest ==")
    from session_census import _src_digest as census_digest

    server_digest = _server_digest_fn()

    # 1) 两处同口径：对真实 src/ 必须相等
    a = census_digest(ROOT / "src")
    b = server_digest()
    check("两份实现对同一目录算出同一摘要", a == b and a != "?", f"{a} / {b}")

    # 2) 路径不存在 → "?"（不是空哈希）
    check("路径不存在 → ?", census_digest(ROOT / "__no_such_dir__") == "?")

    tmp = Path(tempfile.mkdtemp(prefix="dshrag-digest-"))
    try:
        (tmp / "a.py").write_text("x = 1\n", encoding="utf-8")
        d0 = census_digest(tmp)

        (tmp / "cfg.json").write_text("{}\n", encoding="utf-8")
        d1 = census_digest(tmp)
        check("新增非 .py 文件 → 摘要变", d1 != d0, f"{d0} -> {d1}")

        (tmp / "a.py.bak-20260101").write_text("old\n", encoding="utf-8")
        check(".bak 不参与", census_digest(tmp) == d1)

        (tmp / "__pycache__").mkdir()
        (tmp / "__pycache__" / "a.cpython-312.pyc").write_bytes(b"junk")
        check("__pycache__ 不参与", census_digest(tmp) == d1)

        (tmp / "a.py").write_text("x = 2\n", encoding="utf-8")
        check("改 .py → 摘要变", census_digest(tmp) != d1)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
