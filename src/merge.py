"""交接状态字段级三路自动合并（纯标准库，零内部模块依赖）。

目标：多 Agent 并发写同一项目交接卡时，若修改的是互不重叠的字段或互不冲突的列表追加，
服务端直接完成三路合并并发布，避免把假冲突抛回给 LLM 白烧重试轮次；
只有真正改到同一标量字段或同一列表的破坏性编辑时，才返回冲突字段清单。
"""
from __future__ import annotations

from typing import Any

SCALAR_FIELDS = ("baseline", "goal")
LIST_FIELDS = (
    "done",
    "doing",
    "next",
    "decisions",
    "pitfalls",
    "open_questions",
    "files",
    "validation",
    "source_refs",
)


def _norm_item_key(field: str, item: Any) -> Any:
    if field == "files":
        if isinstance(item, dict):
            return ("file", str(item.get("path") or "").strip())
        return ("file", str(item).strip())
    if field == "source_refs":
        if isinstance(item, dict):
            return ("ref", item.get("session_id"), item.get("seq"))
        return ("ref", str(item).strip())
    return ("str", str(item).strip())


def _is_pure_append(field: str, base_list: list[Any], cur_list: list[Any]) -> bool:
    """判断 cur_list 是否保留了 base_list 的全部既有条目（仅追加或更新末尾）。"""
    cur_keys = {_norm_item_key(field, x) for x in cur_list}
    for item in base_list:
        k = _norm_item_key(field, item)
        if k[1] and k not in cur_keys:
            return False
    return True


def _union_lists(field: str, current: list[Any], incoming: list[Any]) -> list[Any]:
    out = list(current)
    if field == "files":
        idx: dict[str, int] = {}
        for i, it in enumerate(out):
            p = (it.get("path") if isinstance(it, dict) else str(it)).strip()
            if p:
                idx[p] = i
        for it in incoming:
            p = (it.get("path") if isinstance(it, dict) else str(it)).strip()
            if not p:
                continue
            if p in idx:
                out[idx[p]] = it
            else:
                idx[p] = len(out)
                out.append(it)
        return out
    if field == "source_refs":
        seen_refs = {
            (r.get("session_id"), r.get("seq"))
            for r in out if isinstance(r, dict)
        }
        for it in incoming:
            if not isinstance(it, dict):
                continue
            rk = (it.get("session_id"), it.get("seq"))
            if rk not in seen_refs:
                seen_refs.add(rk)
                out.append(it)
        return out
    seen = {str(x).strip() for x in out if str(x).strip()}
    for it in incoming:
        s = str(it).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(it)
    return out


def three_way_merge(
    base_meta: dict[str, Any] | None,
    current_meta: dict[str, Any] | None,
    incoming_patch: dict[str, Any],
    *,
    append: bool = False,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """对 incoming_patch 与 current_meta 基于 base_meta 做字段级三路合并。

    返回:
        (merged_patch, auto_merged_fields, conflict_fields)
    - 若 base_meta 为 None（无共同祖先快照），无法判断另一方是否改过，保守返回全部修改字段为冲突。
    - 若 conflict_fields 为空，可直接用 merged_patch 配合当前 revision 提交。
    """
    if not isinstance(base_meta, dict):
        touched = [k for k, v in incoming_patch.items() if v is not None]
        return {}, [], touched

    cur = current_meta if isinstance(current_meta, dict) else {}
    merged: dict[str, Any] = {}
    auto_merged: list[str] = []
    conflicts: list[str] = []

    for key in SCALAR_FIELDS:
        if key not in incoming_patch or incoming_patch[key] is None:
            continue
        inc_val = str(incoming_patch[key]).strip()
        base_val = str(base_meta.get(key) or "").strip()
        cur_val = str(cur.get(key) or "").strip()
        if cur_val == base_val or inc_val == cur_val:
            merged[key] = inc_val
            if cur_val == base_val and inc_val != base_val:
                auto_merged.append(key)
        else:
            conflicts.append(key)

    for key in LIST_FIELDS:
        if key not in incoming_patch or incoming_patch[key] is None:
            continue
        inc_list = list(incoming_patch[key])
        base_list = list(base_meta.get(key) or []) if isinstance(base_meta.get(key), list) else []
        cur_list = list(cur.get(key) or []) if isinstance(cur.get(key), list) else []

        if cur_list == base_list:
            # 另一方未动此列表，直接采纳己方变更
            merged[key] = _union_lists(key, cur_list, inc_list) if append else inc_list
            auto_merged.append(key)
        elif append or _is_pure_append(key, base_list, cur_list):
            # 双方均为增量或当前版本保留了基线全部条目：保留对方成果并合并己方新增项
            base_keys = {_norm_item_key(key, x) for x in base_list}
            inc_added = [x for x in inc_list if _norm_item_key(key, x) not in base_keys] if not append else inc_list
            merged[key] = _union_lists(key, cur_list, inc_added)
            auto_merged.append(key)
        else:
            conflicts.append(key)

    return merged, auto_merged, conflicts
