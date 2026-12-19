# Gemini 接手 · Codex ↔ Antigravity

目标是验证真实客户端可见性和数据源一致性。当前为本地 1.2.0 候选版，基于 4ed1c3e。线上 1.1.0 没有新命令。不要直接安装到用户工作区或推送发布。先看 AGENTS.md、docs/install.md 的 Antigravity 一节及 docs/roadmap.md。保留已有 AGENTS.md、HANDOFF.md 本地改动。

1. 从仓库根运行 `python -B scripts/selftest_antigravity.py`。这是隔离的双库测试，覆盖本地、HTTP、去重、服务下线和卸载。使用 `uv build --out-dir dist/check` 和 `python -B scripts/selftest_wheel.py dist/check` 验收本地包。用独立的 HOME、USERPROFILE、UV_TOOL_DIR、UV_TOOL_BIN_DIR、UV_CACHE_DIR、临时 Git 仓库和测试数据库，确保生成的离线命令解析到候选版。
2. 先验证两端用同一个临时 stdio 数据库。分别 setup codex 和 setup antigravity，再 init。用唯一测试词写入交接和绑定 src/pay.py 的决策。验证另一端可读，换方向再试。记录实际客户端版本、事件名和结果，不记录原始载荷。
3. 对照 src/wm_antigravity.py，确认 agy 和 IDE 的实际文件参数名、cwd、workspacePaths 以及 SessionStart 的 userMessage 是否可见。检查允许编辑时 reason 能否进入模型上下文。若不能，评估在下一次 PreInvocation 注入，避免更改审批行为。不要宣称已实现编辑前强制提示。
4. 单独测临时 HTTP 服务。用户已有全局 Antigravity HTTP 注册，普通 CLI 和新配置的 Codex stdio 未必与之同库。不要把生产数据库用于测试。注意旧 HTTP 服务的 handoff_pack 会更新 last_pack.txt，recall 会更新使用计数。
5. 真实模型调用、修改用户配置、生产部署或发布之前确认授权。没有真实客户端时明确标注模拟验证。
