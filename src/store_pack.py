"""交接包组装、发布状态（灯一）、接手预览与草稿生命周期 Mixin。"""
from __future__ import annotations

from datetime import date
import json
import os
import re
from typing import Any

import card as card_mod
import envcfg
import projects as projects_mod
import schema

# 进 pack 的「长期事实」类型；handoff/checkpoint/session 由各自通道处理
FACT_KINDS = ("decision", "pitfall", "fact", "todo")


def _current(meta, today):
    try:
        return all(date.fromisoformat(str(meta[key])[:10]) >= today
                   for key in ("expires_at", "review_by") if meta.get(key))
    except ValueError:
        return False


class PackMixin:
    """Draft lifecycle, context-pack assembly, Lamp 1 publish state, and multi-entry preview."""

    @projects_mod.once_per_pack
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
                    if dup:
                        mid = int(dup["id"])
                        self._conn.execute(
                            "UPDATE memories SET kind='checkpoint', title=?, content=?, meta_json=?, "
                            "status='draft', superseded_by=NULL, updated_at=?, source=?, session_id=? WHERE id=?",
                            (draft_title, text, meta_json, ts, source, session_id, mid),
                        )
                    else:
                        self._conn.execute(
                            "UPDATE memories SET title=?, content=?, content_hash=?, meta_json=?, "
                            "status='draft', superseded_by=NULL, updated_at=?, source=?, session_id=? WHERE id=?",
                            (draft_title, text, h, meta_json, ts, source, session_id, mid),
                        )
                    self._fts_put(mid, draft_title, text)
                else:
                    mid, is_new = self.remember(
                        project, "checkpoint", draft_title, text,
                        session_id=session_id, status="draft", source=source, meta=payload, revive=True,
                    )
                    if not is_new:
                        self._conn.execute(
                            "UPDATE memories SET kind='checkpoint', title=?, content=?, meta_json=?, "
                            "status='draft', superseded_by=NULL, updated_at=?, source=?, session_id=? WHERE id=?",
                            (draft_title, text, meta_json, ts, source, session_id, mid),
                        )
                        self._fts_put(mid, draft_title, text)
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
        worktree: str | None = None, actor: str = "", realign: bool = False,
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
                realign=realign,
            )
            if outcome.get("status") == "synced":
                try:
                    self.save_publish_snapshot(
                        project, worktree=worktree, actor=actor, include_checkpoint_meta=True,
                    )
                except Exception as exc:  # noqa: BLE001
                    import sys

                    print(f"[workspace-memory] warning: snapshot capture failed after promote_draft for {project}: {exc}", file=sys.stderr)
            return res

    def _supersede_active_checkpoints(self, project: str, ts: str) -> int:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM memories WHERE project=? AND kind='checkpoint' AND status='active'",
                (project,),
            ).fetchall()
            old_ids = [int(r["id"]) for r in rows]
            if not old_ids:
                return 0
            try:
                for i in range(0, len(old_ids), 400):
                    chunk = old_ids[i : i + 400]
                    ph = ",".join("?" * len(chunk))
                    self._conn.execute(
                        f"UPDATE memories SET status='superseded', updated_at=? WHERE id IN ({ph})",
                        (ts, *chunk),
                    )
                    self._conn.execute(f"DELETE FROM vectors WHERE memory_id IN ({ph})", chunk)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            return len(old_ids)

    def snapshot_handoff(
        self,
        project: str,
        *,
        worktree: str | None = None,
        actor: str = "",
        clear_unpublished: bool = False,
    ) -> dict[str, Any]:
        """Capture a freshness snapshot for the current published HANDOFF.md revision."""
        project = self.normalize_project(project)
        path = projects_mod.handoff_path(project)
        with projects_mod.handoff_lock(path):
            disk_text, rev = projects_mod.read_handoff_md(path)
            if disk_text is None or not rev or rev == projects_mod.MISSING_REVISION:
                raise ValueError(f"No HANDOFF.md found for project '{project}'.")
            first_line = disk_text.split("\n", 1)[0].strip()
            is_managed = (
                first_line in projects_mod.HANDOFF_MARKERS
                and not projects_mod.is_file_only_handoff(disk_text)
            )
            cleared = 0
            if is_managed:
                cp = self.get_checkpoint(project)
                if self._managed_disk_drifted(disk_text, rev, cp):
                    raise ValueError(
                        f"Managed HANDOFF.md for '{project}' has drifted from SQLite checkpoint. "
                        "Run sync-from-file first so snapshot metadata matches disk."
                    )
            elif clear_unpublished:
                cleared = self._supersede_active_checkpoints(project, schema.now_iso())
            saved = self.save_publish_snapshot(
                project,
                worktree=worktree,
                actor=actor,
                include_checkpoint_meta=is_managed,
            )
        return {
            "ok": bool(saved),
            "project": project,
            "revision": rev,
            "diskKind": "managed" if is_managed else "manual",
            "snapshotSaved": bool(saved),
            "clearedUnpublished": cleared,
            "publishState": self.publish_state(project),
        }

    def sync_from_file(
        self,
        project: str,
        *,
        force: bool = False,
        worktree: str | None = None,
        actor: str = "",
    ) -> dict[str, Any]:
        """Reconcile SQLite state and snapshot from the current on-disk HANDOFF.md without rewriting disk."""
        project = self.normalize_project(project)
        path = projects_mod.handoff_path(project)
        with projects_mod.handoff_lock(path):
            disk_text, disk_rev = projects_mod.read_handoff_md(path)
            if disk_text is None or not disk_rev or disk_rev == projects_mod.MISSING_REVISION:
                raise ValueError(f"No HANDOFF.md found for project '{project}'.")
            first_line = disk_text.split("\n", 1)[0].strip()
            is_managed = (
                first_line in projects_mod.HANDOFF_MARKERS
                and not projects_mod.is_file_only_handoff(disk_text)
            )
            ts = schema.now_iso()
            if not is_managed:
                cleared = self._supersede_active_checkpoints(project, ts)
                saved = self.save_publish_snapshot(
                    project,
                    worktree=worktree,
                    actor=actor,
                    include_checkpoint_meta=False,
                )
                return {
                    "ok": True,
                    "mode": "manual_snapshot",
                    "project": project,
                    "revision": disk_rev,
                    "clearedUnpublished": cleared,
                    "snapshotSaved": bool(saved),
                    "publishState": self.publish_state(project),
                }
            parts = projects_mod.checkpoint_handoff_parts(disk_text)
            if parts is None:
                raise ValueError(
                    f"Managed HANDOFF.md for '{project}' cannot be split into baseline/card parts."
                )
            disk_baseline, card_body = parts
            parsed_meta, unrecognized = card_mod.parse_card_checked(card_body)
            if unrecognized and not force:
                raise ValueError(
                    f"Unrecognized heading(s) in managed HANDOFF.md for '{project}': "
                    f"{', '.join(unrecognized)}. Pass --force to sync recognized fields anyway."
                )
            if disk_baseline.strip():
                parsed_meta["baseline"] = disk_baseline.strip()
            trim_report: list[str] = []
            mid, _created, card_text = self.checkpoint_put(
                project,
                parsed_meta,
                source="sync-from-file",
                render_handoff=False,
                reset_fields=True,
                trim_report=trim_report,
            )
            aligned_disk = (not trim_report) and (not unrecognized)
            cp = self.get_checkpoint(project)
            if cp is not None:
                updated_meta = dict(cp.meta) if isinstance(cp.meta, dict) else {}
                if aligned_disk:
                    updated_meta["published_revision"] = disk_rev
                else:
                    updated_meta.pop("published_revision", None)
                meta_json = json.dumps(updated_meta, ensure_ascii=False, sort_keys=True)
                with self._lock:
                    try:
                        self._conn.execute(
                            "UPDATE memories SET meta_json=?, updated_at=? WHERE id=?",
                            (meta_json, ts, cp.id),
                        )
                        self._conn.execute(
                            "UPDATE memories SET status='superseded', updated_at=? "
                            "WHERE project=? AND kind='checkpoint' AND status='draft'",
                            (ts, project),
                        )
                        self._conn.commit()
                    except Exception:
                        self._conn.rollback()
                        raise
            self.put_handoff(
                project,
                card_text,
                source=f"checkpoint#{mid}",
                meta={"checkpoint_id": mid},
                _write_file=False,
                _baseline_override=disk_baseline.strip(),
            )
            saved = (
                self.save_publish_snapshot(
                    project,
                    worktree=worktree,
                    actor=actor,
                    include_checkpoint_meta=True,
                )
                if aligned_disk else False
            )
        return {
            "ok": True,
            "mode": "managed_synced",
            "project": project,
            "checkpointId": mid,
            "revision": disk_rev,
            "alignedDisk": aligned_disk,
            "trimmed": trim_report,
            "unrecognizedHeadings": unrecognized,
            "snapshotSaved": bool(saved),
            "publishState": self.publish_state(project),
        }

    def _authority_mode(self) -> str:
        setting = envcfg.get("PROJECT_AUTHORITY", os.environ.get("RAG_PROJECT_AUTHORITY", "")).strip().lower()
        if setting in ("1", "true", "yes", "on"):
            return "on"
        return "auto" if setting in ("", "auto") else "off"

    def project_authority(self) -> bool:
        """Legacy project-name-only access still requires explicit opt-in."""
        return self._authority_mode() == "on"

    def facts_for_pack(self, project: str, limit: int = 40, *, automatic: bool = False) -> list[Any]:
        """长期事实：只取 active 的 decision/pitfall/fact/todo，按 id 升序。"""
        allowed = ("decision", "pitfall") if automatic else FACT_KINDS
        kinds = ",".join("?" * len(allowed))
        if limit <= 0:
            return []
        facts = []
        today = date.today()
        # Filter before counting: path rules or expired rows must not crowd out valid decisions.
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT * FROM memories
                    WHERE project=? AND status='active' AND kind IN ({kinds})
                      AND (?=0 OR source='manual')
                    ORDER BY CASE WHEN json_valid(meta_json) THEN
                        CASE WHEN json_extract(meta_json, '$.priority')='guardrail' THEN 1 ELSE 0 END
                        ELSE 0 END DESC, id DESC""",
                (project, *allowed, int(automatic)),
            )
            try:
                for row in rows:
                    item = self._memory_from_row(row)
                    meta = item.meta or {}
                    if automatic and (meta.get("paths") or meta.get("scope", "project") != "project"
                                      or meta.get("inferred")):
                        continue
                    if not _current(meta, today):
                        continue
                    facts.append(item)
                    if len(facts) == limit:
                        break
            finally:
                rows.close()
        return sorted(facts, key=lambda m: m.id)

    def _query_excerpts(self, project, query, card, visible, authority, budget):
        """Explicit lookup only. Never count a candidate as used or scan other projects."""
        from store_search import tokenize_zh

        terms = {t for t in tokenize_zh(query).split() if len(t) > 1}
        if not terms or budget < 40:
            return ""
        phrases = set(re.findall(r"(?=(\w{4}))", query.casefold()))
        candidates = []

        def consider(source, line, evidence=""):
            line = line.strip()
            if not line or len(line) > 600 or line in visible:
                return
            evidence = evidence or line
            hits = len(terms.intersection(tokenize_zh(evidence).split()))
            # Scattered bigrams alone are weak evidence for a long question.
            if len(terms) >= 8 and 2 <= hits < 6 and not phrases.intersection(re.findall(r"(?=(\w{4}))", evidence.casefold())):
                return
            if hits >= min(2, len(terms)):
                candidates.append((hits, f"[{source}] {line}"))

        for line in (card or "").splitlines():
            if not line.startswith("#"):
                consider("HANDOFF.md", line)
        if authority:
            for m in self.recall(query, project=project, kinds=["decision", "pitfall"],
                                 limit=8, record_usage=False):
                meta = m.meta or {}
                if (m.source != "manual" or meta.get("inferred") or meta.get("scope", "project") != "project"
                        or not _current(meta, date.today()) or m.content in visible):
                    continue
                brief = card_mod.memory_brief(m.content, meta, m.id)
                if brief in visible:
                    continue
                line = f"{m.title} — {brief}"
                if len(line) > 600 or card_mod.est_tokens(line) + 10 > budget:
                    if len(terms) > 2 and not terms.intersection(tokenize_zh(m.title).split()):
                        continue
                    line = f"{m.title} (recall #{m.id})"
                consider(f"{m.kind} #{m.id} · {m.created_at[:10]}", line, f"{m.title} {m.content[:4096]}")
        result = ""
        for _, line in sorted(candidates, key=lambda pair: -pair[0]):
            if line not in result and card_mod.est_tokens(result + line + "\n") <= budget:
                result += line + "\n"
                if result.count("\n") >= 2:
                    break
        return result

    @projects_mod.pack_reads()
    def handoff_pack(
        self,
        project: str,
        budget_tokens: int = 1000,
        with_meta: bool = False,
        fact_limit: int = 40,
        *,
        query: str | None = None,
        worktree: str | None = None,
    ) -> dict[str, Any]:
        project = self.normalize_project(project)
        cp = self.get_checkpoint(project)
        published, revision = self.published_handoff(project)
        h = self.get_handoff(project) if published is None else None
        mode = self._authority_mode()
        verified = mode == "auto" and projects_mod.verified_pack_worktree(project, worktree)
        authority = mode == "on" or verified
        facts = self.facts_for_pack(project, fact_limit, automatic=mode == "auto") if authority else []
        card = published if published is not None else h.content if h else None
        checkpoint = cp.meta if cp and published is None else None
        if published is not None:
            parts = projects_mod.checkpoint_handoff_parts(published)
            if parts is not None:
                baseline, card = parts
                checkpoint = {"baseline": baseline}

        # Keep the opening focused. Explicit larger budgets retain the full eligible set.
        if verified and card and budget_tokens <= 1000:
            guards = [m for m in facts if m.meta.get("priority") == "guardrail"]
            recent = [m for m in facts if m.meta.get("priority") != "guardrail"]
            # Long unsummarized history belongs in recall, never slice an arbitrary prefix.
            if recent and card_mod.est_tokens(card_mod.memory_brief(
                    recent[-1].content, recent[-1].meta, recent[-1].id)) > min(160, budget_tokens // 5):
                recent = []
            facts = sorted(guards + recent[-1:], key=lambda m: m.id)
        fact_dicts = [m.as_dict() for m in facts]
        pack = card_mod.build_pack(
            project, card=card, checkpoint=checkpoint,
            facts=fact_dicts, budget_tokens=budget_tokens, with_meta=with_meta,
        )
        if isinstance(query, str) and query.strip():
            extra = self._query_excerpts(project, query.strip()[:512], card, pack["text"],
                                         authority, min(240, budget_tokens // 4))
            if extra:
                # Mixed CJK/Latin packs can already exceed the approximate character budget.
                adjusted = min(budget_tokens, budget_tokens ** 2 // pack["estTokens"])
                pack = card_mod.build_pack(
                    project, card=card, checkpoint=checkpoint, facts=fact_dicts,
                    budget_tokens=adjusted, with_meta=with_meta, excerpts=extra,
                )
        sess = self.latest_session(project)
        if sess and projects_mod.project_from_cwd(sess.get("cwd")) != project:
            sess = None
        pack["project"] = project
        pack["projectAuthority"] = authority
        pack["authorityMode"] = mode
        pack["hasHandoff"] = published is not None or bool(h)
        pack["handoffRevision"] = revision
        pack["checkpoint"] = bool(cp)
        pack["factCount"] = len(facts)
        pack["expiring"] = self.expiring_memories(project, within_days=7)
        pack["resume"] = self._resume_hint(project, sess)
        pack["publishState"] = self.publish_state(project)
        draft = self.get_draft(project)
        pack["draft"] = None if not draft else {
            "id": draft.id,
            "updated_at": draft.updated_at,
            "preview": (draft.content or "").splitlines()[0][:80] if draft.content else "",
        }
        return pack

    def publish_state(self, project: str) -> dict[str, Any]:
        """Evaluate Lamp 1 (publish state): whether readers see the latest DB checkpoint."""
        project = self.normalize_project(project)
        published, rev = self.published_handoff(project)
        cp = self.get_checkpoint(project)
        has_draft = self.get_draft(project) is not None

        def result(state: str, kind: str, detail: str, *, unpublished: bool = False):
            return {
                "state": state, "disk_kind": kind, "revision": rev,
                "has_unpublished_checkpoint": unpublished, "has_draft": has_draft, "detail": detail,
            }

        if published is None:
            if cp is not None:
                return result("unpublished_db", "missing", "checkpoint stored in SQLite but HANDOFF.md missing",
                              unpublished=True)
            if has_draft:
                return result("draft_only", "missing", "only unpublished draft exists")
            return result("missing", "missing", "no handoff or checkpoint yet")
        if published.partition("\n")[0].strip() not in projects_mod.HANDOFF_MARKERS:
            prior = cp.meta.get("published_revision") if cp and isinstance(cp.meta, dict) else None
            if prior and prior != rev:
                return result("manual_diverged", "manual",
                              "manual HANDOFF.md differs from the last published checkpoint revision")
            if cp is not None and not prior:
                return result("manual_unpublished", "manual",
                              "manual HANDOFF.md with no matching publication record for the DB checkpoint",
                              unpublished=True)
            return result("manual_file_only", "manual", "manual HANDOFF.md")
        if projects_mod.is_file_only_handoff(published):
            return result("synced", "file_only", "file-only managed HANDOFF.md", unpublished=cp is not None)
        if self._managed_disk_drifted(published, str(rev or ""), cp):
            return result("disk_drifted", "managed", "managed HANDOFF.md edited externally since last sync")
        return result("synced", "managed", "managed HANDOFF.md matches SQLite checkpoint")

    @projects_mod.pack_reads()
    def handoff_preview(
        self,
        project: str,
        *,
        worktree: str | None = None,
        budget_tokens: int = 1000,
        activity: list[dict[str, Any]] | None = None,
        activity_formatter: Any = None,
    ) -> dict[str, Any]:
        """Preview what the next agent will actually receive across entrypoints."""
        import freshness as freshness_mod

        project = self.normalize_project(project)
        pub = self.publish_state(project)
        published, rev = self.published_handoff(project)
        mcp_pack = self.handoff_pack(project, budget_tokens=1000, worktree=worktree)
        sess_pack = self.handoff_pack(project, budget_tokens=max(100, min(10000, int(budget_tokens))), worktree=worktree)
        snap = self.get_snapshot(project, rev) if rev and rev != projects_mod.MISSING_REVISION else None
        target_dir = projects_mod.resolve_worktree_dir(project, worktree)
        tracked = freshness_mod.tracked_files_from_cp((snap or {}).get("checkpoint_meta"))
        fresh = freshness_mod.evaluate_freshness(snap, target_dir, tracked_files=tracked)
        claims = self.active_claims(project, limit=3)
        expired = self.recent_expired_claims(project, limit=2)
        act_rows = list(activity or [])

        file_headings = card_mod.extract_headings(published or "")
        mcp_headings = set(card_mod.extract_headings(mcp_pack["text"]))
        sess_headings = set(card_mod.extract_headings(sess_pack["text"]))
        dropped_mcp = [h for h in file_headings if h not in mcp_headings]
        dropped_sess = [h for h in file_headings if h not in sess_headings]
        preserved_sess = [h for h in file_headings if h in sess_headings]

        zh = envcfg.lang() == "zh"
        lines = [f"Workspace Memory · {project}"]
        pub_label = freshness_mod.format_publish_status(pub) or (
            f"发布状态：✓ {pub['state']}" if zh else f"Publish status: ✓ {pub['state']}"
        )
        lines.append(pub_label)
        lines.extend(freshness_mod.format_tail(fresh, claims, expired_claims=expired))
        lines.append("")
        lines.append("接手入口预览" if zh else "Entrypoint coverage")
        lines.append(
            f"  MCP handoff_pack (~1000 tok): {mcp_pack['estTokens']} tok"
            + (f" | dropped: {', '.join(dropped_mcp[:4])}" if dropped_mcp else " | all headings kept")
        )
        lines.append(
            f"  SessionStart (~{budget_tokens} tok): {sess_pack['estTokens']} tok"
            + (f" | dropped: {', '.join(dropped_sess[:4])}" if dropped_sess else " | all headings kept")
        )
        lines.append(
            f"  HANDOFF.md direct: {len(published or '')} chars ({pub['disk_kind']})"
        )
        if pub.get("has_draft"):
            lines.append("  Unpublished draft: yes" if not zh else "  待确认草稿：有")
        if act_rows:
            lines.append("")
            lines.append("客户端事件证据（模型是否采纳：未知）" if zh else "Client hook evidence (model adoption: unknown)")
            for row in act_rows[:6]:
                desc = activity_formatter(row) if callable(activity_formatter) else f"{row.get('event')}: {row.get('calls')} calls"
                lines.append(f"  {row.get('client', '?')} · {desc}")
        return {
            "ok": True,
            "project": project,
            "publishState": pub,
            "freshness": fresh,
            "claims": claims,
            "expiredClaims": expired,
            "entrypoints": {
                "mcp_pack": {
                    "estTokens": mcp_pack["estTokens"],
                    "truncated": mcp_pack["truncated"],
                    "droppedHeadings": dropped_mcp,
                },
                "session_start": {
                    "estTokens": sess_pack["estTokens"],
                    "truncated": sess_pack["truncated"],
                    "preservedHeadings": preserved_sess,
                    "droppedHeadings": dropped_sess,
                },
                "file_direct": {
                    "chars": len(published or ""),
                    "diskKind": pub["disk_kind"],
                    "revision": rev,
                    "headings": file_headings,
                },
            },
            "activity": act_rows,
            "modelAdoption": "unknown",
            "text": "\n".join(lines),
        }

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
