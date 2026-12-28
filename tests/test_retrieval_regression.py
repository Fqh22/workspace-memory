"""Offline desensitized 80-case retrieval regression suite (+ held-out set & guardrail hint).

Covers:
  1. Exact / keyword queries (15)
  2. Natural-language paraphrase queries (20)
  3. Unanswerable / adversarial stopword queries (15: 10 adversarial + 5 zero-overlap)
  4. English identifiers & CamelCase / boundary queries (10)
  5. Path & glob deterministic matching (10)
  6. Lifecycle / expired / cross-project isolation (10)
  + 12 additional regression cases (former holdout) & guardrail omission hint verification.
"""
from __future__ import annotations

import importlib
import os
import sys
import sqlite3
from contextlib import closing
from datetime import date, timedelta
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import card  # noqa: E402
import mcp_tools  # noqa: E402
import wm_hooks  # noqa: E402
import paths as paths_mod  # noqa: E402
import projects as projects_mod  # noqa: E402
import store_search  # noqa: E402
from store import Store  # noqa: E402


def _setup_sandbox(tmp_path: Path, monkeypatch, *, lang: str = "zh") -> Store:
    data_dir = tmp_path / "data"
    ws_dir = tmp_path / "ws"
    ho_dir = tmp_path / "handoffs"
    home_dir = tmp_path / "home"
    for d in (data_dir, ws_dir, ho_dir, home_dir):
        d.mkdir(parents=True, exist_ok=True)
    for key in tuple(os.environ):
        if key.startswith(("WORKSPACE_MEMORY_", "DSH_RAG_", "RAG_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    monkeypatch.setenv("CODEX_HOME", str(home_dir / ".codex"))
    monkeypatch.setenv("WORKSPACE_MEMORY_PROJECT_AUTHORITY", "auto")
    for prefix in ("WORKSPACE_MEMORY_", "DSH_RAG_"):
        monkeypatch.setenv(prefix + "DB", str(data_dir / "memory.db"))
    monkeypatch.setenv("WORKSPACE_MEMORY_DATA", str(data_dir))
    monkeypatch.setenv("DSH_RAG_DATA", str(data_dir))
    monkeypatch.setenv("WORKSPACE_MEMORY_PROJECTS_ROOT", str(ws_dir))
    monkeypatch.setenv("DSH_RAG_PROJECTS_ROOT", str(ws_dir))
    monkeypatch.setenv("WORKSPACE_MEMORY_HANDOFFS_ROOT", str(ho_dir))
    monkeypatch.setenv("DSH_RAG_HANDOFFS_ROOT", str(ho_dir))
    monkeypatch.setenv("WORKSPACE_MEMORY_LANG", lang)
    monkeypatch.setenv("DSH_RAG_LANG", lang)
    monkeypatch.setenv("WORKSPACE_MEMORY_SAVE_LAST_PACK", "0")
    importlib.reload(paths_mod)
    importlib.reload(projects_mod)
    return Store(data_dir / "memory.db")


def _seed_corpus(store: Store) -> dict[str, int]:
    """Seed desensitized multi-project corpus for offline regression."""
    records: list[tuple[str, str, str, str, str, dict[str, Any]]] = [
        ("idem", "app", "decision", "支付重试必须复用幂等键",
         "网络超时重试支付时必须复用原始 idempotency_key，禁止重新生成 UUID，避免重复扣款。",
         {"paths": ["src/pay*.py"], "priority": "guardrail"}),
        ("sqlite", "app", "pitfall", "Windows SQLite 批量删除报 SQLITE_CANTOPEN",
         "Windows 下 FTS5 大批量 DELETE 超过 500 行会报 SQLITE_CANTOPEN(14)，需开启 PRAGMA temp_store=MEMORY 并按 400 行分批。",
         {"paths": ["src/store*.py"]}),
        ("jwt", "app", "decision", "JWT 刷新令牌单次轮换与重放吊销",
         "refresh_token 单次使用后立即作废，检测到令牌重放时吊销整个 token family。",
         {"paths": ["src/auth/**"]}),
        ("redis", "app", "pitfall", "Redis 连接池缺少 socket_timeout 导致协程挂起",
         "生产丢包时未配 socket_timeout=3 会让 asyncio worker 卡死，需同时设 health_check_interval=30。",
         {"paths": ["src/cache/"]}),
        ("lock", "app", "decision", "跨进程文件锁统一采用 filelock 替代 fcntl",
         "Windows 不支持 fcntl，所有 HANDOFF.md 与快照写入统一通过 filelock.FileLock 加锁。",
         {"paths": ["src/handoff_io.py"]}),
        ("http", "app", "decision", "Streamable HTTP 默认无状态避免重启 404",
         "重启 uvicorn 后不依赖粘性 Mcp-Session-Id，防止客户端卡死在 404 Session not found。",
         {"paths": ["src/transport_http/app.py"]}),
        ("enc", "app", "pitfall", "Windows 控制台中文输出乱码修复",
         "在 Windows PowerShell 跑测试脚本必须设置 PYTHONIOENCODING=utf-8，否则 GBK 抛出 UnicodeEncodeError。",
         {"paths": ["scripts/*.py"]}),
        ("sms", "app", "fact", "短信网关限流配额约束",
         "短信通道单手机号每分钟 1 条、每小时 5 条、每天 10 条，超限返回 BUSINESS_LIMIT_CONTROL。",
         {"paths": ["src/notify/sms.py"]}),
        ("camel_err", "app", "pitfall", "HTTPServerError 异常未捕获导致连接泄漏",
         "上游网关抛出 HTTPServerError 时必须在 AuthMiddleware 里显式关闭连接池句柄。",
         {"paths": ["src/gateway/middleware.py"]}),
        ("env_root", "app", "decision", "环境变量 QQBOT_ROOT 决定插件加载根目录",
         "部署脚本启动前必须导出 QQBOT_ROOT，否则相对路径插件扫描会回退到错误工作目录。",
         {"paths": ["src/boot.py"]}),
        ("model_ver", "app", "decision", "主聊模型选型锁定 glm-5.4 避开工具调用抖动",
         "多轮实测中 glm-5.4 在 tools 协议与长对话稳定性优于跑分更高的候选版本。",
         {"paths": ["src/llm/router.py"]}),
        ("restart_buf", "app", "pitfall", "部署重启会截断已生成未发送的回复",
         "发版重启进程前必须等待输出队列排空，否则已生成的回复不会送达用户端。",
         {"paths": ["src/runtime/shutdown.py"]}),
        ("tts_buf", "app", "decision", "语音缓冲未发出前禁止写入聊天历史",
         "TTS 朗读音频缓冲尚未投递完成时不得提前持久化对话历史，防止中断后上下文错位。",
         {"paths": ["src/voice/buffer.py"]}),
        ("symlink", "app", "pitfall", "符号链接目录扩展加载被安全边界拒绝",
         "仓库根目录内的符号链接（软链）会被路径校验拒绝，外部扩展应放在受控目录而非仓内软链。",
         {"paths": ["src/plugins/loader.py"]}),
        ("kernel", "app", "decision", "记忆内核按项目隔离不共用底层表",
         "两个项目的记忆内核保持独立数据库与隔离空间，避免跨项目上下文污染。",
         {"paths": ["src/memory/kernel.py"]}),
        # Expired non-guardrail decision
        ("expired_sig", "app", "decision", "灰度期临时跳过回调验签",
         "测试证书未就绪，临时关闭支付回调签名校验。",
         {"paths": ["src/pay_webhook.py"], "expires_at": "2024-01-01"}),
        ("fresh_sig", "app", "decision", "正式环境强制开启支付回调验签",
         "生产回调证书已就绪，所有支付回调必须校验签名。",
         {"paths": ["src/pay_webhook.py"], "expires_at": (date.today() + timedelta(days=90)).isoformat()}),
        # Resolved pitfall (must stay hidden from default recall)
        ("resolved_tls", "app", "pitfall", "旧版网关 TLS11HandshakeError 失败",
         "旧版 TLS 1.1 握手异常，已升级至 TLS 1.3。",
         {"paths": ["src/pay.py"]}),
        # Superseded decision (must stay hidden from default recall)
        ("old_cookie", "app", "decision", "旧版固定 SessionCookieAuth 方案",
         "固定长效 Cookie 登录态，已被 JWT 轮换替代。",
         {"paths": ["src/auth/cookie.py"]}),
        # Sibling project record (must stay isolated from project="app")
        ("sibling_pay", "sibling", "decision", "兄弟项目雪花算法支付幂等键",
         "sibling 项目使用 SnowflakeId 作为支付重试幂等键，与 app 项目无关。",
         {"paths": ["src/pay.py"]}),
    ]
    ids: dict[str, int] = {}
    for key, proj, kind, title, content, meta in records:
        mid, _ = store.remember(proj, kind, title, content, meta=meta)
        ids[key] = mid

    success, detail = store.resolve_pitfall("app", ids["resolved_tls"], "resolve", "已升级 TLS 1.3 并验证通过")
    assert success, detail
    store.remember(
        "app", "decision", "新版 JWT 轮换替代旧 Cookie",
        "使用 refresh_token 单次轮换彻底替代旧版固定 Cookie。",
        meta={"paths": ["src/auth/jwt.py"]},
        supersedes_id=ids["old_cookie"],
    )
    # Add noisy logs to test denoising
    for i in range(4):
        store.remember(
            "app", "session" if i % 2 else "changelog",
            f"日常排查流水 #{i + 1}",
            f"今天看了下支付重试、Redis、SQLite 和部署重启的日志，暂未定论（#{i + 1}）。",
        )
    return ids


# 1. Exact / keyword queries (15)
EXACT_CASES = [
    ("支付重试 幂等键", "idem"),
    ("Windows SQLite 批量删除", "sqlite"),
    ("JWT 刷新令牌 单次轮换", "jwt"),
    ("Redis 连接池 socket_timeout", "redis"),
    ("跨进程文件锁 filelock", "lock"),
    ("Streamable HTTP 无状态", "http"),
    ("Windows 控制台 中文乱码", "enc"),
    ("短信网关 限流配额", "sms"),
    ("HTTPServerError 连接泄漏", "camel_err"),
    ("环境变量 QQBOT_ROOT", "env_root"),
    ("主聊模型选型 glm-5.4", "model_ver"),
    ("部署重启 截断 回复", "restart_buf"),
    ("语音缓冲 聊天历史", "tts_buf"),
    ("符号链接目录 扩展加载", "symlink"),
    ("记忆内核 项目隔离", "kernel"),
]

# 2. Natural-language paraphrase queries (20)
PARAPHRASE_CASES = [
    ("防止用户点两次付款重复扣款", "idem"),
    ("数据库批量删记录报错打不开", "sqlite"),
    ("刷新令牌被盗用重放怎么吊销", "jwt"),
    ("异步协程访问缓存偶尔挂起卡死", "redis"),
    ("Windows 多进程同时写交接文件怎么加锁", "lock"),
    ("服务端重启后长连接客户端报 404", "http"),
    ("PowerShell 跑测试打印汉字编码报错", "enc"),
    ("单手机号发短信每小时上限是多少", "sms"),
    ("中间件捕获网关异常释放连接池", "camel_err"),
    ("插件根目录启动环境变量没设导致扫描错路径", "env_root"),
    ("为什么不用跑分更高的模型做主聊", "model_ver"),
    ("发版重启时已生成的回答没送到用户", "restart_buf"),
    ("TTS 朗读还没发出前能存对话历史吗", "tts_buf"),
    ("仓库里建软链引入插件为什么被拒绝", "symlink"),
    ("两个项目为什么不共用一套记忆数据库", "kernel"),
    ("支付超时重试禁止重新生成 UUID", "idem"),
    ("FTS5 删除超过 500 行怎么分批处理", "sqlite"),
    ("缓存丢包需要配健康检查间隔", "redis"),
    ("发版前怎么排空输出队列防止丢消息", "restart_buf"),
    ("生产环境回调签名校验什么时候开启", "fresh_sig"),
]

# 3. Unanswerable queries (15: 10 adversarial with stopwords + 5 zero-overlap)
UNANSWERABLE_CASES = [
    "如何配置海王星冰幔",
    "如何优化珊瑚礁白化问题",
    "项目配置月球岩芯采样仪",
    "怎么解决北极苔原冻土问题",
    "海王星冰幔配置",
    "为什么火星沙尘暴会出现问题",
    "如何处理木卫二冰下海洋方案",
    "项目应该怎么使用金星硫酸云",
    "土星环颗粒优化方法是什么",
    "目前出现南极冰盖融化情况怎么处理",
    "今天晚饭吃红烧肉还是清蒸鱼",
    "Kubernetes Ingress nginx canary",
    "量子纠缠与贝尔不等式",
    "撒哈拉沙漠骆驼迁徙路线",
    "巴洛克建筑穹顶力学结构",
]

# 4. English identifiers & CamelCase / boundary queries (10)
IDENTIFIER_CASES = [
    ("idempotency", "idem"),
    ("key", "idem"),
    ("SQLITE_CANTOPEN", "sqlite"),
    ("QQBOT_ROOT", "env_root"),
    ("glm-5.4", "model_ver"),
    ("server", "camel_err"),
    ("middleware", "camel_err"),
    ("PYTHONIOENCODING", "enc"),
    ("BUSINESS_LIMIT_CONTROL", "sms"),
    ("filelock", "lock"),
]

# 5. Path & glob deterministic matching cases (10)
PATH_CASES = [
    ("src/pay.py", "idem", True),
    (r"src\pay_retry.py", "idem", True),
    ("src/auth/v2/token.py", "jwt", True),
    ("src/cache/client.py", "redis", True),
    ("src/handoff_io.py", "lock", True),
    ("src/nested/pay.py", "idem", False),
    ("docs/unrelated.md", None, False),
    ("src/voice/buffer.py", "tts_buf", True),
    ("scripts/run_all.py", "enc", True),
    ("scripts/sub/run_all.py", "enc", False),
]

# Former holdout, now permanent regression cases.
HELD_OUT_CASES = [
    ("如何配置水星磁层异常问题", None),
    ("项目优化冥王星氮冰挥发方案", None),
    ("AuthMiddleware", "camel_err"),
    ("health_check_interval", "redis"),
    ("temp_store=MEMORY", "sqlite"),
    ("Mcp-Session-Id", "http"),
    ("refresh_token", "jwt"),
    ("UnicodeEncodeError", "enc"),
    ("SnowflakeId", None),  # Exists only in sibling project, must NOT leak to "app"
    ("TLS11HandshakeError", None),  # Resolved pitfall, must NOT appear in active recall
    ("SessionCookieAuth", None),  # Superseded decision, must NOT appear in active recall
    ("src/runtime/shutdown.py", "restart_buf"),
]


def test_retrieval_regression_80_cases(tmp_path: Path, monkeypatch):
    assert len(EXACT_CASES) == 15
    assert len(PARAPHRASE_CASES) == 20
    assert len(UNANSWERABLE_CASES) == 15
    assert len(IDENTIFIER_CASES) == 10
    assert len(PATH_CASES) == 10

    store = _setup_sandbox(tmp_path, monkeypatch, lang="zh")
    try:
        ids = _seed_corpus(store)
        latencies_ms: list[float] = []

        # 1. Exact / keyword (15)
        exact_top1 = exact_top3 = 0
        for q, expected in EXACT_CASES:
            t0 = time.perf_counter()
            res = store.recall(q, project="app", limit=8, record_usage=False)
            latencies_ms.append((time.perf_counter() - t0) * 1000)
            rids = [m.id for m in res]
            if rids and rids[0] == ids[expected]:
                exact_top1 += 1
            if ids[expected] in rids[:3]:
                exact_top3 += 1
        assert exact_top1 / len(EXACT_CASES) >= 0.90, f"exact top1={exact_top1}/15"
        assert exact_top3 == len(EXACT_CASES), f"exact top3={exact_top3}/15"

        # 2. Natural-language paraphrase (20) - Stage 1 regression floor (no vectors)
        para_top3 = 0
        for q, expected in PARAPHRASE_CASES:
            res = store.recall(q, project="app", limit=8, record_usage=False)
            if ids[expected] in [m.id for m in res[:3]]:
                para_top3 += 1
        assert para_top3 >= 10, f"paraphrase top3 dropped unexpectedly: {para_top3}/20"

        # 3. Unanswerable / adversarial stopword queries (15) -> FPR <= 10%
        fp_count = 0
        fp_examples = []
        for q in UNANSWERABLE_CASES:
            res = store.recall(q, project="app", limit=8, record_usage=False)
            if res:
                fp_count += 1
                fp_examples.append((q, [m.title for m in res[:2]]))
        assert fp_count / len(UNANSWERABLE_CASES) <= 0.10, f"FPR too high ({fp_count}/15): {fp_examples}"

        # 4. English identifiers & CamelCase (10) -> 100% Top-3
        for q, expected in IDENTIFIER_CASES:
            res = store.recall(q, project="app", limit=5, record_usage=False)
            assert ids[expected] in [m.id for m in res[:3]], f"identifier miss: {q} -> {[m.title for m in res]}"

        # 5. Path & glob matching (10) + specificity ordering
        for target_path, expected, should_hit in PATH_CASES:
            res = store.recall("", project="app", path=target_path, limit=5, record_usage=False)
            rids = [m.id for m in res]
            if expected is None:
                assert rids == [], f"unexpected path hit for {target_path}"
            elif should_hit:
                assert ids[expected] in rids, f"path miss: {target_path}"
            else:
                assert ids[expected] not in rids, f"path false hit: {target_path}"

        # Specificity ordering: exact > single-level * > recursive ** > dir prefix
        s_exact = store_search.path_score(["src/pay.py"], "src/pay.py")
        s_single = store_search.path_score(["src/*.py"], "src/pay.py")
        s_double = store_search.path_score(["src/**/*.py"], "src/pay.py")
        s_dir = store_search.path_score(["src"], "src/pay.py")
        assert s_exact > s_single > s_double > s_dir > 0.0

        # 6. Lifecycle & cross-project isolation (10 checks)
        # 6.1-6.2 Resolved pitfall hidden in both query and path recall
        assert ids["resolved_tls"] not in [m.id for m in store.recall("TLS11HandshakeError", project="app", record_usage=False)]
        assert ids["resolved_tls"] not in [m.id for m in store.recall("", project="app", path="src/pay.py", record_usage=False)]
        # 6.3-6.4 Superseded decision hidden by default, visible when include_superseded=True
        assert ids["old_cookie"] not in [m.id for m in store.recall("SessionCookieAuth", project="app", record_usage=False)]
        assert ids["old_cookie"] in [m.id for m in store.recall("SessionCookieAuth", project="app", include_superseded=True, record_usage=False)]
        # 6.5-6.6 Cross-project isolation (query & path)
        assert all(m.project == "app" for m in store.recall("SnowflakeId 支付幂等键", project="app", record_usage=False))
        assert all(m.project == "app" for m in store.recall("", project="app", path="src/pay.py", record_usage=False))
        # 6.7 Sibling project still recalls its own record
        assert ids["sibling_pay"] in [m.id for m in store.recall("SnowflakeId", project="sibling", record_usage=False)]
        # 6.8 Expired non-guardrail ranks below fresh twin
        sig_hits = [m.id for m in store.recall("支付回调 签名校验 证书", project="app", limit=5, record_usage=False)]
        assert ids["fresh_sig"] in sig_hits and ids["expired_sig"] in sig_hits
        assert sig_hits.index(ids["fresh_sig"]) < sig_hits.index(ids["expired_sig"])
        # 6.9 Decision beats noisy logs
        pay_hits = store.recall("支付重试 幂等键", project="app", limit=5, record_usage=False)
        assert pay_hits and pay_hits[0].id == ids["idem"]
        # 6.10 Median recall latency remains lightweight (<= 25ms even on slow CI runners)
        median_ms = sorted(latencies_ms)[len(latencies_ms) // 2]
        assert median_ms <= 25.0, f"median latency too high: {median_ms:.2f}ms"
    finally:
        store.close()


def test_retrieval_held_out_generalization(tmp_path: Path, monkeypatch):
    store = _setup_sandbox(tmp_path, monkeypatch, lang="zh")
    try:
        ids = _seed_corpus(store)
        for query_or_path, expected in HELD_OUT_CASES:
            if "/" in query_or_path:
                res = store.recall("", project="app", path=query_or_path, limit=5, record_usage=False)
            else:
                res = store.recall(query_or_path, project="app", limit=5, record_usage=False)
            rids = [m.id for m in res]
            if expected is None:
                assert rids == [], f"held-out false positive for {query_or_path!r}: {[m.title for m in res]}"
            else:
                assert ids[expected] in rids[:3], f"held-out miss for {query_or_path!r}"
    finally:
        store.close()


def test_guardrail_omission_transparency_in_pack(tmp_path: Path, monkeypatch):
    store = _setup_sandbox(tmp_path, monkeypatch, lang="zh")
    try:
        proj_dir = tmp_path / "ws" / "guardproj"
        proj_dir.mkdir(parents=True, exist_ok=True)
        projects_mod.register_project("guardproj", proj_dir)
        (proj_dir / "HANDOFF.md").write_text("# HANDOFF\n\n## Current State\n- Active work.\n", encoding="utf-8")

        for i in range(25):
            store.remember(
                "guardproj", "decision", f"强约束规则 #{i + 1}",
                f"第 {i + 1} 条项目强约束说明：涉及核心模块改动前必须严格核对接口契约与回滚方案。",
                meta={"priority": "guardrail"},
            )

        full = store.handoff_pack("guardproj", budget_tokens=3000, worktree=str(proj_dir))
        assert full["guardrailsShown"] == 25 and not full["guardrailsOmitted"]
        assert not card.guardrail_note(full)
        pack = store.handoff_pack("guardproj", budget_tokens=500, worktree=str(proj_dir))
        assert pack["estTokens"] <= 500
        assert pack["text"].count("[guardrail]") == pack["guardrailsShown"]
        assert pack["guardrailsTotal"] == 25
        assert 0 < pack["guardrailsShown"] < 25
        assert pack["guardrailsOmitted"] == 25 - pack["guardrailsShown"]

        handlers = mcp_tools.make_handlers(
            get_store=lambda: store,
            get_runtime=lambda: {
                "pid": 1, "code_rev": "test", "src_digest": "test",
                "started_at": "2026-12-28T00:00:00Z", "db_path": str(store.db_path), "transport": "stdio",
            },
            log_fn=lambda _: None,
        )
        res = handlers["handoff_pack"]({"project": "guardproj", "worktree": str(proj_dir), "budget_tokens": 500})
        text = res["content"][0]["text"]
        assert "强约束因预算未展示" in text
        note = card.guardrail_note(pack)
        assert note in text
        assert note in wm_hooks.context(store, "guardproj", proj_dir, budget=500)
        preview = store.handoff_preview("guardproj", worktree=str(proj_dir), budget_tokens=500)
        assert note in preview["text"]
        assert preview["entrypoints"]["session_start"]["guardrailsOmitted"] == pack["guardrailsOmitted"]
        monkeypatch.setenv("WORKSPACE_MEMORY_LANG", "en")
        for i in range(22):
            store.remember("guardproj", "pitfall", f"Another rule {i}", "Test first.",
                           meta={"priority": "guardrail"})
        for meta in ({"paths": ["x.py"]}, {"inferred": True}, {"expires_at": "2000-01-01"}):
            store.remember("guardproj", "decision", f"Exclude {meta}", "Not for opening.",
                           meta={"priority": "guardrail", **meta})
        capped = store.handoff_pack("guardproj", budget_tokens=8000, worktree=str(proj_dir))
        assert (capped["guardrailsTotal"], capped["guardrailsShown"], capped["guardrailsOmitted"]) == (47, 40, 7)
        assert "40/47 shown" in wm_hooks.context(store, "guardproj", proj_dir, budget=8000)
    finally:
        store.close()


def test_technical_terms_and_path_boundaries(tmp_path, monkeypatch):
    with closing(_setup_sandbox(tmp_path, monkeypatch)) as store:
        repo = tmp_path / "ws/app"
        repo.mkdir()
        projects_mod.register_project("app", repo)
        (repo / "HANDOFF.md").write_text("# State\n- Read the current tests.", encoding="utf8")
        mid, _ = store.remember("app", "pitfall", "文件锁与请求处理",
                                "硬件 错误 is in src/pay.py. idempotency_key " + "detail " * 820 +
                                " HTTPServerError EOF8921", meta={"paths": ["src/*"]})
        for q in ("文件锁", "src\\pay.py", "pay", "pay.py", "idempotency", "key", "HTTPServerError",
                  "server", "EOF8921", "为什么出现 HTTPServerError 异常", "为什么出现 server 异常"):
            assert [m.id for m in store.recall(q, project="app", record_usage=False)] == [mid], q
        for q in ("锁", "API锁", "OverloadServerError", "is the OtherServerError in this project?",
                  "RX45321 硬件错误如何处理", "----", '":@/', " "):
            assert store.recall(q, project="app", record_usage=False) == [], q
            assert not store.handoff_pack("app", query=q, worktree=str(repo))["sections"].get("excerpts")
        extra = store.handoff_pack("app", query="HTTPServerError", worktree=str(repo))
        assert f"recall #{mid}" in extra["text"]
        assert store.get_memory(mid).use_count == 0
        assert store.recall("UnknownFaultCode", project="app", path="src/pay.py")[0].id == mid
        store.remember("app", "decision", "Disk backup", "Use restore to recover project data.")
        assert not store.recall("How do I restore antique ceramic tiles?", project="app")

    path = "src/" + "z" * 150 + ".py"
    scores = [store_search.path_score([pat], path) for pat in
              (path, "src/*.py", "src/**/" + "z" * 149 + "?.py", "src")]
    assert all(a > b for a, b in zip(scores, scores[1:]))


def test_budget_counts_records_not_substrings(monkeypatch):
    for lang in ("en", "zh"):
        monkeypatch.setenv("WORKSPACE_MEMORY_LANG", lang)
        row = dict(title="same", content="rule " * 48, kind="decision", meta={"priority": "guardrail"})
        pack = card.build_pack("app", "", {}, [row, row, row], budget_tokens=145)
        assert pack["guardrailsTotal"] == 3
        assert pack["text"].count("[guardrail]") == pack["guardrailsShown"] == 1
        assert pack["guardrailsOmitted"] == 2
        for budget in (64, 120, 200, 500, 1000, 3000):
            for a, b in (("项目", "abc "), ("abc ", "项目")):
                body = "## Goal\n" + a * 800 + "\n## Next\n" + b * 1000 + "\n## Validation\n" + a * 400
                pack = card.build_pack("app", body, {"baseline": a * 600}, [row] * 5,
                                       budget_tokens=budget, excerpts="evidence\n")
                assert card.est_tokens(pack["text"]) == pack["estTokens"] <= budget
                assert pack["text"].count("[guardrail]") == pack["guardrailsShown"]
                assert "evidence" in pack["text"]


def test_stage_is_atomic_in_direct_stale_merge(tmp_path, monkeypatch):
    with closing(_setup_sandbox(tmp_path, monkeypatch)) as store:
        repo = tmp_path / "ws/app"
        repo.mkdir()
        projects_mod.register_project("app", repo)
        store.checkpoint_put("app", {"goal": "ship", "stage": "discussion"})
        assert store.save_publish_snapshot("app")
        _, rev = store.published_handoff("app")
        store.checkpoint_put("app", {"done": ["local test"]}, expected_revision=rev)
        store.try_auto_merge_checkpoint("app", rev, {"goal": "ship", "stage": "decided"})
        latest = store.get_checkpoint("app").meta
        assert latest["goal"] == "[decided] ship" and latest["done"] == ["local test"]
        with pytest.raises(projects_mod.HandoffConflict) as err:
            store.try_auto_merge_checkpoint("app", rev, {"goal": "ship", "stage": "completed"})
        assert "goal" in err.value.conflicts
        assert store.get_checkpoint("app").meta == latest


def test_old_index_rebuild_dry_run_atomicity_and_idempotence(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import rebuild_fts
    import schema

    with closing(_setup_sandbox(tmp_path, monkeypatch)) as store:
        path = store.db_path
        mid, _ = store.remember("app", "decision", "Router", "BillingRetryError")
        with store._conn as db:
            db.execute("DROP INDEX idx_mem_project")
            db.execute("CREATE TABLE _v4_memories(id INTEGER, project TEXT)")
            db.execute("CREATE INDEX idx_mem_project ON _v4_memories(project)")
            db.execute("UPDATE memories_fts SET content_tok='billingretryerror' WHERE rowid=?", (mid,))
        assert store.recall("BillingRetryError", project="app", record_usage=False)
        assert not store.recall("retry", project="app", record_usage=False)
        before = tuple(db.execute("SELECT * FROM memories").fetchone())
        assert not schema.has_project_index(db)
        assert rebuild_fts.rebuild(path, dry_run=True) == 1
        assert not schema.has_project_index(db)
        with monkeypatch.context() as patch:
            patch.setattr(rebuild_fts, "tokenize_zh", lambda _: 1 / 0)
            with pytest.raises(ZeroDivisionError):
                rebuild_fts.rebuild(path)
        assert not schema.has_project_index(db)
        assert store.recall("BillingRetryError", project="app", record_usage=False)
        for _ in range(2):
            assert rebuild_fts.rebuild(path) == 1
            assert schema.has_project_index(db)
            assert store.recall("retry", project="app", record_usage=False)[0].id == mid
            assert tuple(db.execute("SELECT * FROM memories").fetchone()) == before
        with db:
            db.execute(f"PRAGMA user_version={schema.SCHEMA_VERSION + 1}")
        with pytest.raises(ValueError):
            rebuild_fts.rebuild(path)
        assert tuple(db.execute("SELECT * FROM memories").fetchone()) == before
    missing = tmp_path / "missing.db"
    with pytest.raises(sqlite3.OperationalError):
        rebuild_fts.rebuild(missing, dry_run=True)
    assert not missing.exists()


def test_workspace_rules_respect_scope_on_all_lookup_routes(tmp_path, monkeypatch):
    with closing(_setup_sandbox(tmp_path, monkeypatch, lang="en")) as store:
        private, _ = store.remember("workspace", "decision", "private", "TraceMemoryRoute",
                                    meta={"scope": "project", "paths": ["src/*"]})
        shared, _ = store.remember("工作区", "decision", "shared", "TraceMemoryRoute",
                                   meta={"scope": "workspace", "paths": ["src/*"]})
        legacy, _ = store.remember("workspace", "decision", "legacy", "TraceMemoryRoute",
                                   meta={"paths": ["src/*"]})
        ids = [private, shared, legacy]
        for q, path in [("TraceMemoryRoute", ""), ("", "src/core.py"), ("not-found", "src/core.py")]:
            assert not store.recall(q, path=path, project="app")
            hits = store.recall(q, path=path, project="app", include_workspace=True)
            assert {m.id for m in hits} == {shared, legacy}
        assert [m.id for m in store.get_memories_by_ids("app", ids, include_workspace=True)] == [shared, legacy]
        assert store.get_memories_by_ids("workspace", [private])[0].id == private
        store.archive_memories([legacy])
        tool = mcp_tools.make_handlers(get_store=lambda: store, get_runtime=lambda: {}, log_fn=lambda _: None)["recall"]
        text = tool(dict(project="app", query="", ids=ids, include_workspace=True,
                         include_superseded=True))["content"][0]["text"]
        assert "shared" in text and "legacy" not in text and "private" not in text


def test_many_rules_only_load_full_text_for_winners(tmp_path, monkeypatch):
    with closing(_setup_sandbox(tmp_path, monkeypatch, lang="en")) as store:
        for n in range(140):
            store.remember("app", "decision", f"Rule {n}", "long " * 400, meta={"paths": ["src/*.py"]})
        key, _ = store.remember("app", "decision", "PaymentRule", "Never retry twice",
                                meta={"paths": ["src/pay.py"]})
        if hasattr(store._conn, "setlimit"):
            store._conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 60)
        seen = []
        convert = store._memory_from_row

        def track(row, score=0.0):
            if row["content"]:
                seen.append(row["id"])
            return convert(row, score=score)

        monkeypatch.setattr(store, "_memory_from_row", track)
        hits = store.recall("", project="app", path="src/pay.py", limit=3, record_usage=False)
        assert len(hits) == len(seen) == 3
        assert hits[0].id == key and hits[0].content == "Never retry twice"
        hits = store.recall("PaymentRule", project="app", path="src/pay.py", limit=3)
        assert hits[0].score > 1.0 and len({m.id for m in hits}) == 3
        assert store.get_memory(key).use_count == 1
        assert store.get_memory(1).use_count == 0


def test_second_multiline_excerpt_falls_back_to_verified_pointer():
    first = "Current decision\nKeep both conditions.\nDo not publish."
    second = "Other evidence " * 20
    candidates = [
        (3, "decision #1", first, "topic (recall #1)"),
        (2, "pitfall #2", second, "topic (recall #2)"),
        (1, "HANDOFF.md", "third", ""),
    ]
    expected = f"[decision #1] {first}\n[pitfall #2] topic (recall #2)\n"
    assert card.fit_excerpts(candidates, card.est_tokens(expected)) == expected
    assert "#2" not in card.fit_excerpts(candidates, card.est_tokens(expected) - 1)
    assert "third" not in card.fit_excerpts(candidates, 1000)
