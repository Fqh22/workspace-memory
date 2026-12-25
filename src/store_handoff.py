"""交接与看板域：checkpoint 读写、草稿采纳、HANDOFF.md 发布与上下文包组装。

作为 Mixin 组合进 Store。
"""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from typing import Any

import card as card_mod
import envcfg
import merge as merge_mod
import projects as projects_mod
import schema

# 进 pack 的「长期事实」类型；handoff/checkpoint/session 由各自通道处理
FACT_KINDS = ("decision", "pitfall", "fact", "todo")
MAX_SUPERSEDED_HANDOFFS = 15


class HandoffMixin:
    """结构化状态（checkpoint）、草稿（draft）与交接看板发布。"""

    def _prune_superseded_handoffs(self, project: str, keep: int = MAX_SUPERSEDED_HANDOFFS) -> int:
        """保留最近 N 条失效 handoff，超出部分连带 FTS 与向量一并清理（须持有 self._lock）。"""
        rows = self._conn.execute(
            "SELECT id FROM memories WHERE project=? AND kind='handoff' AND status='superseded' "
            "ORDER BY id DESC LIMIT -1 OFFSET ?",
            (project, max(0, int(keep))),
        ).fetchall()
        old_ids = [int(r["id"]) for r in rows]
        if not old_ids:
            return 0
        self._fts_delete_many(old_ids)
        for i in range(0, len(old_ids), 400):
            chunk = old_ids[i : i + 400]
            ph = ",".join("?" * len(chunk))
            self._conn.execute(f"DELETE FROM vectors WHERE memory_id IN ({ph})", chunk)
            self._conn.execute(f"DELETE FROM memories WHERE id IN ({ph})", chunk)
        return len(old_ids)

    def put_handoff(
        self,
        project: str,
        content: str,
        session_id: str | None = None,
        source: str = "manual",
        meta: dict[str, Any] | None = None,
        *,
        expected_revision: str | None = None,
        publication: dict[str, str] | None = None,
        _write_file: bool = True,
        _baseline_override: str | None = None,
    ) -> int:
        """写入项目交接卡：先发布 HANDOFF.md 成功后再落 SQLite，避免写盘失败导致双源分叉。"""
        project = self.normalize_project(project)
        from_checkpoint = source.startswith("checkpoint")
        md_content = content
        if from_checkpoint:
            base = _baseline_override
            if base is None:
                try:
                    cp = self.get_checkpoint(project)
                    base = str((cp.meta or {}).get("baseline") or "").strip() if cp else ""
                except Exception:  # noqa: BLE001
                    base = ""
            if base:
                md_content = (
                    projects_mod.checkpoint_baseline_header() + base
                    + projects_mod.CHECKPOINT_CARD_SEPARATOR + content
                )
        if _write_file:
            status, detail = projects_mod.write_handoff_md(
                project, md_content, schema.now_iso(),
                expected_revision=expected_revision,
                file_only=expected_revision is not None and not from_checkpoint,
                checkpoint=from_checkpoint,
            )
            if publication is not None:
                publication.update(status=status, detail=detail)
            if status in ("conflict", "failed"):
                return 0
        handoff_title = "项目交接卡" if envcfg.lang() == "zh" else "Project Handoff"
        content_clean = (content or "").strip()
        h = self._hash(project, handoff_title, content_clean)
        ts = schema.now_iso()
        with self._lock:
            old_active = [
                int(r["id"])
                for r in self._conn.execute(
                    "SELECT id FROM memories WHERE project=? AND kind='handoff' AND status='active' AND content_hash != ?",
                    (project, h),
                ).fetchall()
            ]
            try:
                for i in range(0, len(old_active), 400):
                    chunk = old_active[i : i + 400]
                    ph = ",".join("?" * len(chunk))
                    self._conn.execute(
                        f"UPDATE memories SET status='superseded', updated_at=? WHERE id IN ({ph})",
                        (ts, *chunk),
                    )
                    self._conn.execute(f"DELETE FROM vectors WHERE memory_id IN ({ph})", chunk)
                mid, _ = self.remember(
                    project, "handoff", handoff_title, content_clean,
                    session_id=session_id, source=source, meta=meta, revive=True,
                )
            except Exception:
                self._conn.rollback()
                raise
            try:
                if old_active:
                    for i in range(0, len(old_active), 400):
                        chunk = old_active[i : i + 400]
                        ph = ",".join("?" * len(chunk))
                        self._conn.execute(
                            f"UPDATE memories SET superseded_by=? WHERE id IN ({ph})",
                            (mid, *chunk),
                        )
                    self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            try:
                if self._prune_superseded_handoffs(project):
                    self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            if old_active:
                self._invalidate_vec_cache()
        return mid

    @staticmethod
    def _append_list_items(key: str, existing: list[Any], incoming: list[Any]) -> list[Any]:
        """增量追加列表条目并去重：files 按 path 更新，source_refs 按 (session_id, seq) 去重，其余按文本去重。"""
        out = list(existing)
        if key == "files":
            idx_by_path: dict[str, int] = {}
            for i, it in enumerate(out):
                p = (it.get("path") if isinstance(it, dict) else str(it)).strip()
                if p:
                    idx_by_path[p] = i
            for it in incoming:
                p = (it.get("path") if isinstance(it, dict) else str(it)).strip()
                if not p:
                    continue
                if p in idx_by_path:
                    out[idx_by_path[p]] = it
                else:
                    idx_by_path[p] = len(out)
                    out.append(it)
            return out
        if key == "source_refs":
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

    def get_checkpoint(self, project: str) -> Any | None:
        project = self.normalize_project(project)
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM memories WHERE project=? AND kind='checkpoint' "
                "AND status='active' ORDER BY id DESC LIMIT 1",
                (project,),
            ).fetchone()
        return self._memory_from_row(r) if r else None

    def checkpoint_put(
        self,
        project: str,
        patch: dict[str, Any],
        session_id: str | None = None,
        source: str = "manual",
        render_handoff: bool = True,
        reembed: bool = True,
        *,
        expected_revision: str | None = None,
        publication: dict[str, str] | None = None,
        reset_fields: bool = False,
        trim_report: list[str] | None = None,
        append: bool = False,
    ) -> tuple[int, bool, str]:
        """写入/合并结构化状态，返回 (id, 是否新建, 渲染出的卡正文)。"""
        project = self.normalize_project(project)
        with projects_mod.handoff_lock(projects_mod.handoff_path(project)):
            return self._checkpoint_put_locked(
                project, patch, session_id=session_id, source=source,
                render_handoff=render_handoff, reembed=reembed,
                expected_revision=expected_revision, publication=publication,
                reset_fields=reset_fields, trim_report=trim_report, append=append,
            )

    def _checkpoint_put_locked(
        self,
        project: str,
        patch: dict[str, Any],
        session_id: str | None = None,
        source: str = "manual",
        render_handoff: bool = True,
        reembed: bool = True,
        *,
        expected_revision: str | None = None,
        publication: dict[str, str] | None = None,
        reset_fields: bool = False,
        trim_report: list[str] | None = None,
        append: bool = False,
    ) -> tuple[int, bool, str]:
        prev = self.get_checkpoint(project)
        draft = self.get_draft(project)
        if session_id is None and prev and not reset_fields:
            session_id = prev.session_id
        meta: dict[str, Any] = dict(prev.meta) if prev and not reset_fields else {}
        # The first inventory is historical evidence. Never carry it into a user's progress report.
        if source == "init" and patch.get("recent_commits"):
            meta["recent_commits"] = patch["recent_commits"][:5]
        else:
            meta.pop("recent_commits", None)
        for key in ("baseline", "goal"):
            if key in patch and patch[key] is not None:
                meta[key] = str(patch[key]).strip()
        for key in (
            "done", "doing", "next", "decisions", "pitfalls", "open_questions",
            "files", "validation", "source_refs",
        ):
            if key in patch and patch[key] is not None:
                incoming = list(patch[key])
                if append and isinstance(meta.get(key), list):
                    meta[key] = self._append_list_items(key, meta[key], incoming)
                else:
                    meta[key] = incoming
        ts = schema.now_iso()
        meta["updated_at"] = ts
        meta, trimmed_fields = card_mod.trim_checkpoint_meta(meta)
        if trim_report is not None and trimmed_fields:
            trim_report.extend(trimmed_fields)

        title = "项目状态" if envcfg.lang() == "zh" else "Project Checkpoint"
        card_text = card_mod.render_card(project, meta)
        meta_json = json.dumps(meta, ensure_ascii=False, sort_keys=True)
        outcome = publication if publication is not None else {}
        base_text = str(meta.get("baseline") or "").strip()

        if render_handoff:
            md_content = (
                projects_mod.checkpoint_baseline_header() + base_text
                + projects_mod.CHECKPOINT_CARD_SEPARATOR + card_text
                if base_text
                else card_text
            )
            status, detail = projects_mod.write_handoff_md(
                project, md_content, ts,
                expected_revision=expected_revision,
                file_only=False,
                checkpoint=True,
            )
            outcome.update(status=status, detail=detail)
            if status in ("conflict", "failed"):
                return (prev.id if prev else 0), False, card_text

        with self._lock:
            try:
                created = prev is None
                body_changed = False
                if created:
                    mid, _ = self.remember(
                        project, "checkpoint", title, card_text,
                        session_id=session_id, source=source, meta=meta,
                    )
                else:
                    mid = prev.id
                    new_hash = self._hash(project, title, card_text)
                    dup = self._conn.execute(
                        "SELECT id FROM memories WHERE content_hash = ? AND id != ?",
                        (new_hash, mid),
                    ).fetchone()
                    if dup:
                        mid = int(dup["id"])
                        pre_old = [
                            int(r["id"])
                            for r in self._conn.execute(
                                "SELECT id FROM memories WHERE project=? AND kind='checkpoint' AND status='active' AND id != ?",
                                (project, mid),
                            ).fetchall()
                        ]
                        for i in range(0, len(pre_old), 400):
                            chunk = pre_old[i : i + 400]
                            ph = ",".join("?" * len(chunk))
                            self._conn.execute(
                                f"UPDATE memories SET status='superseded', superseded_by=?, updated_at=? WHERE id IN ({ph})",
                                (mid, ts, *chunk),
                            )
                            self._conn.execute(f"DELETE FROM vectors WHERE memory_id IN ({ph})", chunk)
                        self._conn.execute(
                            "UPDATE memories SET title=?, status='active', meta_json=?, updated_at=?, session_id=? WHERE id=?",
                            (title, meta_json, ts, session_id, mid),
                        )
                        body_changed = True
                    else:
                        body_changed = (prev.content or "") != card_text
                        self._conn.execute(
                            "UPDATE memories SET title=?, content=?, content_hash=?, meta_json=?, "
                            "status='active', updated_at=?, source=?, session_id=? WHERE id=?",
                            (title, card_text, new_hash, meta_json, ts, source, session_id, mid),
                        )
                        if body_changed:
                            self._fts_put(mid, title, card_text)
                    self._touch_project(project, ts)

                old_cp = [
                    int(r["id"])
                    for r in self._conn.execute(
                        "SELECT id FROM memories WHERE project=? AND kind='checkpoint' AND status='active' AND id != ?",
                        (project, mid),
                    ).fetchall()
                ]
                for i in range(0, len(old_cp), 400):
                    chunk = old_cp[i : i + 400]
                    ph = ",".join("?" * len(chunk))
                    self._conn.execute(
                        f"UPDATE memories SET status='superseded', superseded_by=?, updated_at=? WHERE id IN ({ph})",
                        (mid, ts, *chunk),
                    )
                    self._conn.execute(f"DELETE FROM vectors WHERE memory_id IN ({ph})", chunk)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            if body_changed or old_cp:
                self._invalidate_vec_cache()

        if reembed:
            self.schedule_reembed(mid, title, card_text)
        if render_handoff:
            self.put_handoff(
                project, card_text, session_id=session_id,
                source=f"checkpoint#{mid}", meta={"checkpoint_id": mid},
                expected_revision=expected_revision, publication=outcome,
                _write_file=False, _baseline_override=base_text,
            )
        if draft and (not render_handoff or outcome.get("status") in ("synced", "manual")):
            draft_meta = json.dumps(draft.meta, ensure_ascii=False, sort_keys=True)
            with self._lock:
                try:
                    self._conn.execute(
                        "UPDATE memories SET status='superseded', updated_at=? "
                        "WHERE id=? AND status='draft' AND meta_json=? AND session_id IS ?",
                        (ts, draft.id, draft_meta, draft.session_id),
                    )
                    self._conn.commit()
                except Exception:
                    self._conn.rollback()
                    raise
        return mid, created, card_text

    def save_publish_snapshot(
        self,
        project: str,
        *,
        worktree: str | None = None,
        actor: str = "",
        include_checkpoint_meta: bool = True,
    ) -> bool:
        """在文件锁内采集并保存当前已发布 HANDOFF.md 版本对应的现场快照。"""
        from pathlib import Path as _Path

        import freshness as freshness_mod

        project = self.normalize_project(project)
        _, new_rev = self.published_handoff(project)
        if not new_rev or new_rev == projects_mod.MISSING_REVISION:
            return False
        target_dir = None
        if worktree and isinstance(worktree, str) and worktree.strip():
            p = _Path(worktree.strip())
            if p.is_absolute() and p.is_dir():
                try:
                    target_dir = p.resolve(strict=True)
                except (OSError, RuntimeError):
                    target_dir = None
        if target_dir is None:
            target_dir = projects_mod.project_dir(project)
        cp_meta: dict[str, Any] = {}
        tracked: list[str] = []
        if include_checkpoint_meta:
            cp_obj = self.get_checkpoint(project)
            cp_meta = dict(cp_obj.meta) if cp_obj else {}
            for item in (cp_meta.get("files") or []):
                if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].strip():
                    tracked.append(item["path"].strip())
                elif isinstance(item, str) and item.strip():
                    tracked.append(item.strip())
        if target_dir is not None:
            snap = freshness_mod.capture_snapshot(target_dir, tracked_files=tracked, actor=actor)
        elif include_checkpoint_meta:
            snap = {"kind": "meta", "actor": actor}
        else:
            return False
        if include_checkpoint_meta:
            snap["checkpoint_meta"] = cp_meta
        self.save_snapshot(project, new_rev, snap)
        return True

    def get_baseline(self, project: str) -> str:
        cp = self.get_checkpoint(project)
        return str(cp.meta.get("baseline") or "") if cp else ""

    def get_draft(self, project: str) -> Any | None:
        project = self.normalize_project(project)
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM memories WHERE project=? AND kind='checkpoint' "
                "AND status='draft' ORDER BY id DESC LIMIT 1",
                (project,),
            ).fetchone()
        return self._memory_from_row(r) if r else None

    def checkpoint_draft(
        self,
        project: str,
        meta: dict[str, Any],
        session_id: str | None = None,
        source: str = "archive-draft",
        *,
        only_if_stop_or_missing: bool = False,
        stop_fingerprint: str | None = None,
    ) -> int | None:
        """写一份状态草稿（不覆盖生效状态）。同项目只留最新一份草稿。"""
        project = self.normalize_project(project)
        payload = dict(meta)
        payload["draft"] = True
        payload["updated_at"] = schema.now_iso()
        ts = payload["updated_at"]
        text = card_mod.render_card(project, payload)
        meta_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

        with projects_mod.handoff_lock(projects_mod.handoff_path(project)), self._lock:
            prev = self.get_draft(project)
            if only_if_stop_or_missing and prev is not None:
                prev_meta = prev.meta if isinstance(prev.meta, dict) else {}
                if (
                    not str(prev.source or "").endswith("-stop")
                    or not prev_meta.get("stop_fingerprint")
                    or (stop_fingerprint and prev_meta.get("stop_fingerprint") == stop_fingerprint)
                ):
                    return None
            draft_title = "项目状态草稿" if envcfg.lang() == "zh" else "Project Checkpoint Draft"
            try:
                if prev is not None:
                    mid = prev.id
                    h = self._hash(project, draft_title, text)
                    dup = self._conn.execute(
                        "SELECT id FROM memories WHERE content_hash = ? AND id != ?",
                        (h, mid),
                    ).fetchone()
                    if not dup:
                        self._conn.execute(
                            "UPDATE memories SET title=?, content=?, content_hash=?, meta_json=?, "
                            "status='draft', updated_at=?, source=?, session_id=? WHERE id=?",
                            (draft_title, text, h, meta_json, ts, source, session_id, mid),
                        )
                        self._fts_put(mid, draft_title, text)
                        self._invalidate_vec_cache()
                else:
                    mid, _ = self.remember(
                        project, "checkpoint", draft_title, text,
                        session_id=session_id, status="draft", source=source, meta=payload,
                    )
                self._conn.execute(
                    "UPDATE memories SET status='superseded', updated_at=? "
                    "WHERE project=? AND kind='checkpoint' AND status='draft' AND id != ?",
                    (ts, project, mid),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return mid

    def drop_draft(self, project: str) -> int:
        project = self.normalize_project(project)
        with self._lock:
            try:
                cur = self._conn.execute(
                    "UPDATE memories SET status='superseded', updated_at=? "
                    "WHERE project=? AND kind='checkpoint' AND status='draft'",
                    (schema.now_iso(), project),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            return int(cur.rowcount or 0)

    def promote_draft(
        self, project: str, session_id: str | None = None, *,
        expected_revision: str | None = None, publication: dict[str, str] | None = None,
        worktree: str | None = None, actor: str = "",
    ) -> tuple[int, bool, str] | None:
        """把草稿并入生效状态（草稿字段优先），作废草稿并在锁内记录现场快照。"""
        project = self.normalize_project(project)
        if not self.get_draft(project):
            return None
        outcome = publication if publication is not None else {}
        with self.handoff_update(project, expected_revision) as (revision, file_only):
            draft = self.get_draft(project)
            if not draft:
                return None
            res = self.checkpoint_put(
                project, draft.meta, session_id=session_id or draft.session_id, source="draft-promote",
                expected_revision=revision, publication=outcome, reset_fields=file_only,
            )
            if outcome.get("status") in ("synced", "manual"):
                try:
                    self.save_publish_snapshot(
                        project, worktree=worktree, actor=actor, include_checkpoint_meta=True,
                    )
                except Exception:  # noqa: BLE001
                    pass
            return res

    def project_authority(self) -> bool:
        """`project` 键是否可信到能拿来决定注入 facts 段（默认关闭）。"""
        if envcfg.get("PROJECT_AUTHORITY").lower() in ("1", "true", "yes", "on"):
            return True
        if os.environ.get("RAG_PROJECT_AUTHORITY", "").strip().lower() in ("1", "true", "yes", "on"):
            return True
        return False

    def facts_for_pack(self, project: str, limit: int = 40) -> list[Any]:
        """长期事实：只取 active 的 decision/pitfall/fact/todo，按 id 升序。"""
        kinds = ",".join("?" * len(FACT_KINDS))
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT * FROM memories
                    WHERE project=? AND status='active' AND kind IN ({kinds})
                    ORDER BY id DESC LIMIT ?""",
                (project, *FACT_KINDS, int(limit)),
            ).fetchall()
        return [self._memory_from_row(r) for r in reversed(rows)]

    def handoff_pack(
        self,
        project: str,
        budget_tokens: int = 3000,
        with_meta: bool = False,
        fact_limit: int = 40,
    ) -> dict[str, Any]:
        project = self.normalize_project(project)
        cp = self.get_checkpoint(project)
        h = self.get_handoff(project)
        published, revision = self.published_handoff(project)
        authority = self.project_authority()
        facts = self.facts_for_pack(project, fact_limit) if authority else []
        card = published if published is not None else h.content if h else None
        checkpoint = cp.meta if cp and published is None else None
        if published is not None:
            parts = projects_mod.checkpoint_handoff_parts(published)
            if parts is not None:
                baseline, card = parts
                checkpoint = {"baseline": baseline}
        pack = card_mod.build_pack(
            project,
            card=card,
            checkpoint=checkpoint,
            facts=[m.as_dict() for m in facts],
            budget_tokens=budget_tokens,
            with_meta=with_meta,
        )
        sess = self.latest_session(project)
        if sess and projects_mod.project_from_cwd(sess.get("cwd")) != project:
            sess = None
        pack["project"] = project
        pack["projectAuthority"] = authority
        pack["hasHandoff"] = published is not None or bool(h)
        pack["handoffRevision"] = revision
        pack["checkpoint"] = bool(cp)
        pack["factCount"] = len(facts)
        pack["expiring"] = self.expiring_memories(project, within_days=7)
        pack["resume"] = self._resume_hint(project, sess)
        draft = self.get_draft(project)
        pack["draft"] = None if not draft else {
            "id": draft.id,
            "updated_at": draft.updated_at,
            "preview": (draft.content or "").splitlines()[0][:80] if draft.content else "",
        }
        return pack

    def published_handoff(self, project: str) -> tuple[str | None, str | None]:
        project = self.normalize_project(project)
        directory = projects_mod.project_dir(project)
        if directory is None:
            return None, None
        return projects_mod.read_handoff_md(directory / "HANDOFF.md")

    @contextmanager
    def handoff_update(self, project: str, expected_revision: str | None):
        """Validate a shared write before changing SQLite and serialize cooperating writers."""
        project = self.normalize_project(project)
        directory = projects_mod.project_dir(project)
        path = projects_mod.handoff_path(project)
        with projects_mod.handoff_lock(path):
            if directory is None:
                yield None, False
                return
            text, revision = projects_mod.read_handoff_md(path)
            status = projects_mod.handoff_write_status(
                text, revision, expected_revision, require_revision=True,
            )
            if status == "conflict":
                raise projects_mod.HandoffConflict(
                    "交接版本已变更或缺失。请先读取当前 HANDOFF.md，再提交 expected_revision。"
                    if envcfg.lang() == "zh" else
                    "Handoff revision changed or missing. Re-read HANDOFF.md and pass expected_revision."
                )
            yield revision, projects_mod.is_file_only_handoff(text)

    def try_auto_merge_checkpoint(
        self,
        project: str,
        expected_revision: str | None,
        patch: dict[str, Any],
        *,
        session_id: str | None = None,
        publication: dict[str, str] | None = None,
        trim_report: list[str] | None = None,
        append: bool = False,
        worktree: str | None = None,
        actor: str = "",
    ) -> tuple[int, bool, str, list[str]]:
        """在文件锁内尝试基于 expected_revision 祖先快照做字段级三路自动合并。

        若无祖先快照、目标为手工看板或存在真实字段冲突，仍抛出 HandoffConflict（冲突时附带字段 diff）。
        """
        zh = envcfg.lang() == "zh"
        project = self.normalize_project(project)
        exp_rev = str(expected_revision or "").strip()
        if not exp_rev or exp_rev == projects_mod.MISSING_REVISION:
            raise projects_mod.HandoffConflict(
                "交接版本已变更或缺失。请先读取当前 HANDOFF.md，再提交 expected_revision。"
                if zh else
                "Handoff revision changed or missing. Re-read HANDOFF.md and pass expected_revision."
            )
        base_snap = self.get_snapshot(project, exp_rev)
        base_meta = base_snap.get("checkpoint_meta") if isinstance(base_snap, dict) else None
        if not isinstance(base_meta, dict):
            raise projects_mod.HandoffConflict(
                "交接版本已变更（缺少基线快照，无法自动合并）。请先读取当前 HANDOFF.md，再提交 expected_revision。"
                if zh else
                "Handoff revision changed (no base snapshot for auto-merge). Re-read HANDOFF.md and pass expected_revision."
            )

        path = projects_mod.handoff_path(project)
        with projects_mod.handoff_lock(path):
            text, cur_rev = projects_mod.read_handoff_md(path)
            first_line = text.split("\n", 1)[0].strip() if text is not None else ""
            if (
                text is None
                or first_line not in projects_mod.HANDOFF_MARKERS
                or projects_mod.is_file_only_handoff(text)
            ):
                raise projects_mod.HandoffConflict(
                    "交接看板已由外部/手工更新且无托管结构。请先读取当前 HANDOFF.md，再提交 expected_revision。"
                    if zh else
                    "HANDOFF.md was updated externally/manually without managed structure. Re-read HANDOFF.md and pass expected_revision."
                )
            cur_cp = self.get_checkpoint(project)
            cur_meta = dict(cur_cp.meta) if cur_cp else {}
            merged_patch, auto_merged, conflicts = merge_mod.three_way_merge(
                base_meta, cur_meta, patch, append=append,
            )
            if conflicts:
                diffs = merge_mod.conflict_diffs(base_meta, cur_meta, patch, conflicts)
                raise projects_mod.HandoffConflict(
                    f"交接版本已变更，以下字段存在并发冲突：{', '.join(conflicts)}。"
                    "请先读取当前 HANDOFF.md 并手动合并后再提交。"
                    if zh else
                    f"Handoff revision changed with conflicting edits in: {', '.join(conflicts)}. "
                    "Re-read HANDOFF.md, merge manually, and retry.",
                    conflicts=conflicts,
                    diffs=diffs,
                )
            outcome = publication if publication is not None else {}
            mid, created, card_text = self.checkpoint_put(
                project,
                merged_patch,
                session_id=session_id,
                expected_revision=cur_rev,
                publication=outcome,
                reset_fields=False,
                trim_report=trim_report,
                append=False,
            )
            if outcome.get("status") == "synced":
                try:
                    self.save_publish_snapshot(
                        project, worktree=worktree, actor=actor, include_checkpoint_meta=True,
                    )
                except Exception:  # noqa: BLE001
                    pass
            return mid, created, card_text, auto_merged

    def _resume_hint(self, project: str, sess: dict[str, Any] | None) -> dict[str, Any]:
        """判断最近会话是否适合直接恢复。"""
        if not sess:
            return {"sessionId": None, "advice": None}
        compact = int(sess.get("compact_count") or 0)
        started = sess.get("started_at") or ""
        summary = str(sess.get("title") or "")[:60]

        age_hours: float | None = None
        if started:
            try:
                from datetime import datetime as _dt

                age_hours = (_dt.now().astimezone() - _dt.fromisoformat(started)).total_seconds() / 3600
            except (ValueError, TypeError):
                age_hours = None

        zh = envcfg.lang() == "zh"
        if age_hours is not None and age_hours > 24:
            advice = (
                f"最近会话是 {age_hours / 24:.0f} 天前的（{summary}），缓存早已过期、现场也凉了；"
                "按这个 pack 开新局。"
                if zh else
                f"Latest session is {age_hours / 24:.0f} day(s) old ({summary}); "
                "start a fresh session from this pack."
            )
        elif compact == 0:
            if age_hours is not None:
                advice = (
                    f"最近会话 {sess['session_id']}（{started}，{summary}）没有被压缩过，"
                    f"距今 {age_hours:.0f} 小时；优先在 DSH 里恢复它，而不是开新会话。"
                    if zh else
                    f"Latest session {sess['session_id']} ({started}, {summary}) was not compacted "
                    f"({age_hours:.0f}h ago); resume it in DSH instead of starting over."
                )
            else:
                advice = (
                    f"最近会话 {sess['session_id']}（{started}，{summary}）没有被压缩过，优先恢复它。"
                    if zh else
                    f"Latest session {sess['session_id']} ({started}, {summary}) was not compacted; prefer resuming it."
                )
        else:
            advice = (
                f"最近会话 {sess['session_id']}（{started}）压缩过 {compact} 次，"
                "现场已被截断；按这个 pack 开新会话更稳。"
                if zh else
                f"Latest session {sess['session_id']} ({started}) was compacted {compact} time(s); "
                "start a fresh session from this pack."
            )
        return {
            "sessionId": sess["session_id"],
            "startedAt": started,
            "title": summary,
            "compactCount": compact,
            "ageHours": round(age_hours, 1) if age_hours is not None else None,
            "advice": advice,
        }
