"""后台向量化工作队列与连接关闭 Mixin。"""
from __future__ import annotations

import queue
import threading

import envcfg
import schema
from store_search import _pack_f32


class EmbedMixin:
    """Async background embedding queue and graceful store shutdown."""

    def _embed_worker(self) -> None:
        while True:
            item = self._embed_queue.get()
            if item is None:
                self._embed_queue.task_done()
                break
            mid, title, content = item
            try:
                if not self._closing:
                    with self._lock:
                        row = self._conn.execute(
                            "SELECT title, content, status FROM memories WHERE id = ?", (mid,)
                        ).fetchone()
                    if row and row["status"] == "active":
                        import embed

                        use_title = row["title"] or title
                        use_content = row["content"] or content
                        vecs = embed.embed([f"{use_title}\n{use_content}"])
                        if vecs and not self._closing:
                            dim, raw = _pack_f32(vecs[0])
                            with self._lock:
                                row2 = self._conn.execute(
                                    "SELECT status FROM memories WHERE id = ?", (mid,)
                                ).fetchone()
                                if row2 and row2["status"] == "active":
                                    try:
                                        self._conn.execute(
                                            """INSERT OR REPLACE INTO vectors(memory_id, model, dim, vec, updated_at)
                                               VALUES (?,?,?,?,?)""",
                                            (mid, embed.MODEL_NAME, dim, raw, schema.now_iso()),
                                        )
                                        self._conn.commit()
                                    except Exception:
                                        self._conn.rollback()
                                        raise
                                    self._invalidate_vec_cache()
            except Exception:  # noqa: BLE001
                pass
            finally:
                with self._embed_cond:
                    left = self._embed_pending.get(mid, 1) - 1
                    if left <= 0:
                        self._embed_pending.pop(mid, None)
                    else:
                        self._embed_pending[mid] = left
                    if not self._embed_pending:
                        self._embed_cond.notify_all()
                self._embed_queue.task_done()

    def schedule_reembed(self, memory_id: int, title: str, content: str) -> bool:
        """将向量重算投递到后台队列；ASYNC_EMBED 关闭时回退同步执行。"""
        import embed

        if embed.BACKEND == "off":
            return False
        async_flag = envcfg.get("ASYNC_EMBED", "1").strip().lower()
        if async_flag in ("0", "false", "no", "off"):
            self._reembed(int(memory_id), title, content)
            return True
        mid = int(memory_id)
        with self._embed_cond:
            if self._closing or self._closed:
                return False
            if self._embed_thread is None or not self._embed_thread.is_alive():
                self._embed_thread = threading.Thread(
                    target=self._embed_worker,
                    name="wm-embed-worker",
                    daemon=True,
                )
                self._embed_thread.start()
            try:
                self._embed_queue.put_nowait((mid, title, content))
            except queue.Full:
                return False
            self._embed_pending[mid] = self._embed_pending.get(mid, 0) + 1
        return True

    def embed_queue_size(self) -> int:
        with self._embed_cond:
            return sum(self._embed_pending.values())

    def flush_embed_queue(self, timeout: float = 5.0) -> bool:
        import time as _time

        deadline = _time.monotonic() + max(0.0, float(timeout))
        with self._embed_cond:
            while self._embed_pending:
                remaining = deadline - _time.monotonic()
                if remaining <= 0:
                    return False
                self._embed_cond.wait(timeout=remaining)
            return True

    def close(self) -> None:
        """停止后台向量线程并关闭 SQLite 连接（幂等）。"""
        thread: threading.Thread | None = None
        with self._embed_cond:
            if self._closed:
                return
            self._closing = True
            thread = self._embed_thread
            if thread is not None and thread.is_alive():
                try:
                    self._embed_queue.put_nowait(None)
                except queue.Full:
                    pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        with self._embed_cond:
            self._closed = True
            self._embed_pending.clear()
            self._embed_cond.notify_all()
        with self._lock:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass

    def _reembed(self, memory_id: int, title: str, content: str) -> None:
        """重算一条记忆的向量。

        失败不算错：关键词检索仍然可用，下次 reembed/backfill 会补上。
        所有「改了正文」的路径都该走这里，漏一个就会「改了还按旧内容召回」。
        """
        try:
            import embed  # 延迟导入：纯文本操作不必付这份开销

            vecs = embed.embed([f"{title}\n{content}"])
            if vecs:
                self.add_vector(int(memory_id), vecs[0], embed.MODEL_NAME)
        except Exception:  # noqa: BLE001
            pass
