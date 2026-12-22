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


def _non_empty_keys(field: str, items: list[Any]) -> list[Any]:
    out: list[Any] = []
    for item in items:
        k = _norm_item_key(field, item)
        if k[1]:
            out.append(k)
    return out


def _is_pure_append(field: str, base_list: list[Any], cur_list: list[Any]) -> bool:
    """判断 cur_list 是否保留了 base_list 的全部既有条目，或属于防膨胀滑窗前缀淘汰后的追加。"""
    base_keys = _non_empty_keys(field, base_list)
    cur_keys = _non_empty_keys(field, cur_list)
    cur_set = set(cur_keys)
    if all(k in cur_set for k in base_keys):
        return True
    # 识别 trim_checkpoint_meta 的滑窗头部淘汰：base 尾部子序列仍是 cur 前缀，且长度未缩水。
    if base_keys and len(cur_keys) >= len(base_keys):
        n_base = len(base_keys)
        for k in range(1, n_base):
            tail = base_keys[k:]
            if cur_keys[: len(tail)] == tail:
                return True
    return False


def _fmt_diff_value(val: Any) -> Any:
    if isinstance(val, list):
        return [str(x)[:160] for x in val[:6]]
    s = str(val or "").strip()
    return s[:240]


def conflict_diffs(
    base_meta: dict[str, Any] | None,
    current_meta: dict[str, Any] | None,
    incoming_patch: dict[str, Any],
    conflict_fields: list[str],
) -> dict[str, dict[str, Any]]:
    """为冲突字段生成紧凑的 base / current / incoming 三方对照摘要。"""
    base = base_meta if isinstance(base_meta, dict) else {}
    cur = current_meta if isinstance(current_meta, dict) else {}
    diffs: dict[str, dict[str, Any]] = {}
    for field in conflict_fields:
        diffs[field] = {
            "base": _fmt_diff_value(base.get(field, [] if field in LIST_FIELDS else "")),
            "current": _fmt_diff_value(cur.get(field, [] if field in LIST_FIELDS else "")),
            "incoming": _fmt_diff_value(incoming_patch.get(field, [] if field in LIST_FIELDS else "")),
        }
    return diffs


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
        elif append:
            # 显式增量追加模式：保留对方成果并合并己方新增项
            merged[key] = _union_lists(key, cur_list, inc_list)
            auto_merged.append(key)
        elif _is_pure_append(key, base_list, cur_list):
            base_keys_list = _non_empty_keys(key, base_list)
            base_set = set(base_keys_list)
            inc_set = set(_non_empty_keys(key, inc_list))
            cur_set = set(_non_empty_keys(key, cur_list))
            # 若己方在非 append 模式下删除了仍在 current 中的既有条目，判定为并发增删冲突，避免静默复活。
            removed_by_inc = (base_set - inc_set) & cur_set
            if removed_by_inc:
                conflicts.append(key)
            else:
                inc_added = [x for x in inc_list if _norm_item_key(key, x) not in base_set]
                merged[key] = _union_lists(key, cur_list, inc_added)
                auto_merged.append(key)
        else:
            conflicts.append(key)

    return merged, auto_merged, conflicts
