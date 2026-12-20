"""交接卡与上下文包：把结构化状态渲染成文本。

三样东西，各司其职：

    结构化状态（checkpoint）  机器写、机器读，字段齐全，存在 memories.meta_json
        ↓ render_card()
    交接卡（handoff）          人读的一段文字，也落一份 md 到项目目录
        ↓ build_pack()
    上下文包（pack）           新会话开场要读的那一坨，**为缓存前缀优化过**

## 为什么 pack 要单独一层

DeepSeek 的上下文缓存是**逐 token 前缀精确匹配**：只有从第一个字开始完全一样，
后面的 token 才算命中。所以「把最新状态写在最前面」这件事，等于每次开场都
把整段前缀改写一遍，缓存全部失效。

这里的分层顺序就是为这个设计的：

    0 基线      几乎不变（技术栈、目录、红线）  ← 跨会话稳定，缓存能一直命中
    1 长期事实  决策/坑，按写入顺序升序排列      ← 只在末尾追加
    2 当前状态  交接卡（会变）
    3 下一步    会变

**变化的东西一律排在后面**，这样新会话的请求前缀能命中上一段的缓存，
只有末尾几十到几百 token 需要重算。

pack 里不写时间戳/id/score —— 这些字段每次都不同，写进前缀就是自毁缓存。
需要元信息时显式传 with_meta=True。
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Iterable

# 粗略换算：中文约 1 token ≈ 1.6 字符；用于预算而不是计费
CHARS_PER_TOKEN = 1.6

# 托管交接写入侧条目上限：白板只留当下快照，不记流水账（旧历史留在 SQLite superseded 链里）
CHECKPOINT_LIMITS: dict[str, int] = {
    "done": 6,
    "next": 5,
    "validation": 5,
    "doing": 4,
    "files": 10,
    "open_questions": 5,
}
MANUAL_CARD_WARN_CHARS = 4000


def trim_checkpoint_meta(meta: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """对合并后的结构化状态执行防膨胀裁剪：列表字段超限时保留最新（尾部）条目。"""
    out = dict(meta)
    trimmed: list[str] = []
    for key, limit in CHECKPOINT_LIMITS.items():
        val = out.get(key)
        if isinstance(val, list) and len(val) > limit:
            out[key] = val[-limit:]
            trimmed.append(f"{key}({len(val)}→{limit})")
    return out, trimmed

SECTION_ORDER = ("baseline", "facts", "card", "next")
BASELINE_HEADER = "## 0 · 基线（稳定）\n"
CARD_HEADER = "## 2 · 当前状态\n"
CARD_MORE = "\n…（已截断，完整状态用 handoff_get）\n"
PRIORITY_HEADINGS = ("### 当前目标", "### 下一步", "### 验收结果")

FACTS_HEADER = "## 1 · 长期事实（按时间顺序，不改写）\n"
# 截断时换一句 header：读者得知道「更早的被省略了」，而不是以为自己看全了
FACTS_HEADER_TRUNC = "## 1 · 长期事实（按时间顺序，不改写；更早的被省略，用 recall 查）\n"


def est_tokens(text: str) -> int:
    return max(1, round(len(text) / CHARS_PER_TOKEN))


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def _bullets(items: Iterable[Any], prefix: str = "- ") -> str:
    lines: list[str] = []
    for it in items:
        s = str(it).strip()
        if not s:
            continue
        # 一条里有多行时保持缩进，避免破坏 markdown 结构
        parts = s.splitlines()
        lines.append(prefix + parts[0])
        lines.extend("  " + p for p in parts[1:] if p.strip())
    return "\n".join(lines)


def source_ref_labels(refs: Iterable[Any]) -> list[str]:
    return [f"`session_id={ref['session_id']}` · `seq={ref['seq']}`" for ref in refs
            if isinstance(ref, dict) and isinstance(ref.get("session_id"), str) and ref["session_id"].strip()
            and type(ref.get("seq")) is int and ref["seq"] >= 0]


def render_card(project: str, cp: dict[str, Any]) -> str:
    """checkpoint → 交接卡正文（确定性输出：同样的输入永远同样的字节）。"""
    out: list[str] = []
    goal = str(cp.get("goal") or "").strip()
    if goal:
        out += ["### 当前目标", goal, ""]

    for key, title in (
        ("next", "下一步"), ("validation", "验收结果"), ("done", "已完成"),
        ("doing", "进行中"), ("recent_commits", "近期提交（仅供参考）"),
    ):
        items = [str(x) for x in (cp.get(key) or []) if str(x).strip()]
        if items:
            out += [f"### {title}", _bullets(items), ""]

    files = [f if isinstance(f, dict) else {"path": f} for f in (cp.get("files") or [])]
    paths = [f for f in files if isinstance(f.get("path"), str) and f["path"].strip()]
    if paths:
        out += ["### 现场文件"]
        out += [f"- `{f['path']}`" + (f" —— {f['why']}" if f.get("why") else "") for f in paths]
        out += [""]

    refs = source_ref_labels(cp.get("source_refs") or [])
    if refs:
        out += ["### 会话事件", _bullets(refs), ""]

    open_q = [str(x) for x in (cp.get("open_questions") or []) if str(x).strip()]
    if open_q:
        out += ["### 未决问题", _bullets(open_q), ""]

    body = "\n".join(out).strip()
    return body or f"（{project} 还没有结构化状态）"


def _shrink_facts(section: str, budget: int) -> str:
    """把事实段收缩到 budget 字符以内：**保留最新的（尾部）**，且只在条目边界切。

    为什么必须从尾部留：facts 按 id 升序传入（旧 → 新），截断取开头等于把
    最近写的决策/坑全丢掉 —— 那恰恰是开场最需要的东西。2026-11-06 审视时
    实际踩到：dsh-rag / companion-bot 的 3000 预算只留下 id 2..108 那批最老的。
    """
    if not section or budget <= 0:
        return ""
    body = section[len(FACTS_HEADER):] if section.startswith(FACTS_HEADER) else section
    items = [x.strip() for x in body.split("\n\n") if x.strip()]
    if not items:
        return ""
    kept: list[str] = []
    used = len(FACTS_HEADER_TRUNC)
    for item in reversed(items):
        cost = len(item) + 2          # 条目之间用 \n\n 连接
        if used + cost > budget:
            break
        kept.append(item)
        used += cost
    if not kept:
        return ""
    if len(kept) == len(items):
        return section              # 一条都没砍，保持原字节（缓存前缀稳定）
    return FACTS_HEADER_TRUNC + "\n\n".join(reversed(kept)) + "\n\n"


def _shrink_card(section: str, budget: int) -> str:
    keep = budget - len(CARD_HEADER) - len(CARD_MORE)
    if keep <= 0:
        return ""
    body = section[len(CARD_HEADER):].rstrip()
    prioritized: dict[str, str] = {}
    remainder = []
    for block in re.split(r"\n\n(?=### )", body):
        heading, _, text = block.partition("\n")
        if heading in PRIORITY_HEADINGS and text and heading not in prioritized:
            prioritized[heading] = text
        else:
            remainder.append(block)
    priority = [(heading, prioritized[heading]) for heading in PRIORITY_HEADINGS if heading in prioritized]
    opening = "\n\n".join(f"{heading}\n{text}" for heading, text in priority)
    ordered = "\n\n".join([opening, *remainder]) if opening and remainder else opening or body
    prefix = ordered[:keep].rstrip()
    if len(opening) > keep:
        # Rebalance the three opening fields if a long goal or next-step list would hide the others.
        while priority:
            overhead = sum(len(heading) + 1 for heading, _ in priority) + 2 * (len(priority) - 1)
            room = keep - overhead
            if room >= len(priority):
                break
            priority.pop()
        if priority:
            blocks = []
            for index, (heading, text) in enumerate(priority):
                excerpt = text[:room // (len(priority) - index)].rstrip()
                blocks.append(f"{heading}\n{excerpt}")
                room -= len(excerpt)
            prefix = "\n\n".join(blocks)
    return CARD_HEADER + prefix + CARD_MORE


def build_pack(
    project: str,
    card: str | None,
    checkpoint: dict[str, Any] | None,
    facts: list[dict[str, Any]],
    budget_tokens: int = 3000,
    with_meta: bool = False,
) -> dict[str, Any]:
    """拼出上下文包。

    facts 由调用方按 **id 升序** 传入（旧 → 新），这样新增事实只会追加在末尾。
    返回 {text, version, baselineVersion, bytes, estTokens, truncated, sections}
    """
    cp = checkpoint or {}
    baseline = str(cp.get("baseline") or "").strip()
    next_items = [str(x) for x in (cp.get("next") or []) if str(x).strip()]

    baseline_section = ""
    if baseline:
        baseline_section = BASELINE_HEADER + baseline.strip() + "\n\n"

    facts_section = ""
    fact_lines: list[str] = []
    for f in facts:
        title = str(f.get("title") or "").strip()
        content = str(f.get("content") or "").strip()
        if not title and not content:
            continue
        kind = str(f.get("kind") or "")
        if with_meta:
            fact_lines.append(f"[{kind} #{f.get('id')}] {title}\n{content}")
        else:
            fact_lines.append(f"[{kind}] {title}\n{content}")
    if fact_lines:
        facts_section = FACTS_HEADER + "\n\n".join(fact_lines) + "\n\n"

    card_section = ""
    if card and card.strip():
        card_section = CARD_HEADER + card.strip() + "\n\n"

    # 「下一步」只在没有卡的时候单独列 —— 有卡时卡里已经有一段，重复一遍纯属浪费 token
    next_section = ""
    if next_items and not card_section:
        next_section = "## 3 · 下一步\n" + _bullets(next_items) + "\n\n"

    header = (
        f"# 项目上下文包 · {project}\n"
        f"<!-- 由 dsh-rag 生成；基线不变则这一段字节不变，可跨会话复用前缀缓存 -->\n"
    )

    sections = {
        "baseline": baseline_section,
        "facts": facts_section,
        "card": card_section,
        "next": next_section,
    }

    limit_chars = int(budget_tokens * CHARS_PER_TOKEN)
    truncated: list[str] = []

    def total() -> int:
        return len(header) + sum(len(sections[k]) for k in SECTION_ORDER)

    if total() > limit_chars and sections["facts"]:
        # 把预算切给 facts 的部分算出来（总量减去其余各段）
        budget_for_facts = limit_chars - (total() - len(sections["facts"]))
        sections["facts"] = _shrink_facts(sections["facts"], budget_for_facts)
        truncated.append("facts")

    active = "card" if card_section else "next"
    available = max(0, limit_chars - len(header))
    if total() > limit_chars and baseline_section:
        reserve = min(len(sections[active]), 640, available * 2 // 3)
        keep = available - reserve - len(BASELINE_HEADER) - 4
        if keep < len(baseline):
            sections["baseline"] = BASELINE_HEADER + baseline[:keep].rstrip() + "…\n\n" if keep > 0 else ""
            truncated.append("baseline")

    if total() > limit_chars and sections[active]:
        room = max(0, len(sections[active]) - (total() - limit_chars))
        sections[active] = (_shrink_card(sections[active], room) if card_section
                            else sections[active][:room].rstrip())
        truncated.append(active)

    text = header + "".join(sections[k] for k in SECTION_ORDER)
    text = text.rstrip() + "\n"

    return {
        "text": text,
        "version": _hash(text),
        "baselineVersion": _hash(baseline_section) if baseline_section else None,
        "chars": len(text),
        "estTokens": est_tokens(text),
        "truncated": truncated,
        "sections": {k: len(v) for k, v in sections.items()},
    }


def describe_pack_header(pack: dict[str, Any]) -> str:
    """一行元信息（放在 pack 之外用，绝不进缓存前缀）。"""
    return (
        f"pack v{pack['version']} · 约 {pack['estTokens']} token · "
        f"基线 v{pack['baselineVersion'] or '无'}"
        + (f" · 已裁剪 {','.join(pack['truncated'])}" if pack["truncated"] else "")
    )
