"""recall 准确率测量：回答一个问题——字面检索是不是坏的。

不是给「有效读取」判及格。结论空间事先写死：
  字面命中率高 → 检索层（字面）可用，三个 NO-GO 维持（依据是消费数据，不是检索质量）
  命中率低     → 才知道「读取能力」是短板，修法是小修（补向量 / 调 bigram 权重）

注意两条容易被读错的：
- top1 没有置信度语义：该给对时常常给不对，不该给时也总是给（unanswerable 组会硬凑），
  所以 recall 结果只能当线索，不能当事实；「看分数拒答」不能靠这份数据支撑。
- 语义召回没有证据：改说法 top1 低而向量通道「可用」，说明显示可用 ≠ 行为有效。

A 组：从库里抽的 12 条，gold id 已知；一半原词、一半改说法。
B 组：今晚的真实问题，先人工判定库里有没有答案；没有的记 unanswerable。

跑法：python scripts/recall_eval.py
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import embed  # noqa: E402
import store as store_mod  # noqa: E402

# (query, gold_id, variant)
A_CASES = [
    ("面板按钮和小鲸鱼挂件为什么位置冲突", 18, "原词"),
    ("右下角那个浮着的玩偶把设置按钮挡住了", 18, "改说法"),
    ("表情包 0 次是阈值调不准还是门控层放错了", 96, "原词"),
    ("为什么它从来不发图，是不是判断条件放错地方了", 96, "改说法"),
    ("第五轮评审哪几条做了", 216, "原词"),
    ("之前那次评审最后落地了哪些改动", 216, "改说法"),
    ("文件只下载一次是怎么实现的", 278, "原词"),
    ("同一个附件被重复处理的问题最后怎么解决的", 278, "改说法"),
    ("agentd 收件箱清理时间是几点", 281, "原词"),
    ("临时收下的文件多久自动删一次", 281, "改说法"),
    ("主动消息循环进内核是哪一阶段", 466, "原词"),
    ("它自己主动开口那套东西最后放在哪一层", 466, "改说法"),
    ("AGENTS.md 和护栏自检是怎么落地的", 477, "原词"),
    ("怎么让后面接手的 AI 遵守约定", 477, "改说法"),
    ("forget 真删是在哪个阶段做的", 498, "原词"),
    ("删掉一条记忆时连带清了哪些表", 498, "改说法"),
    ("P3 收尾时哪些没迁", 506, "原词"),
    ("哪些模块最后决定不接入契约层", 506, "改说法"),
    ("_prepare_profile 缺 await 是什么后果", 510, "原词"),
    ("画像注入没生效是因为少了个什么", 510, "改说法"),
    ("无来源断言用软规则加影子检测", 532, "原词"),
    ("它瞎编数字这事能不能彻底杜绝", 532, "改说法"),
    ("雷区清单和关系小抄是怎么定的", 551, "原词"),
    ("外部评审给出的选料建议最后怎么用的", 551, "改说法"),
]

# (query, gold_id or None, 说明)
B_CASES = [
    ("识图那个 bug 后来怎么修的", 563, "answerable"),
    ("表情包为什么一直不发", 565, "answerable"),
    ("CATCHING_RULE 为什么改成收窄状态不明", None, "unanswerable（今晚改的，未入库）"),
    ("SELF_CHECK 最后定了几类", None, "unanswerable（今晚改的，未入库）"),
    ("share_tier 闸门是什么", None, "unanswerable（今晚刚做，未入库）"),
]


def main() -> None:
    s = store_mod.Store()
    missing = s.missing_vector_ids() if hasattr(s, "missing_vector_ids") else []
    print("== 运行态 ==")
    print("  embed backend      :", getattr(embed, "BACKEND", "?"))
    print("  projectAuthority   :", s.project_authority())
    print("  缺向量的 active 记忆:", len(missing) if missing else "未提供 API")
    print("  查询不带 project 参数（project 键不可信，见 HANDOFF）")
    print()

    def run(query: str, gold: int | None) -> tuple[int | None, list]:
        hits = s.recall(query, limit=8)
        rank = None
        for i, m in enumerate(hits, 1):
            if gold is not None and m.id == gold:
                rank = i
                break
        return rank, hits

    print("== A 组：库内可答（gold 已知）==")
    buckets = {"原词": [], "改说法": []}
    for q, gold, variant in A_CASES:
        rank, hits = run(q, gold)
        buckets[variant].append(rank)
        top = hits[0].title[:26] if hits else "(空)"
        mark = "✓" if rank and rank <= 3 else ("·" if rank else "✗")
        print(f"  {mark} [{variant:3}] rank={rank or '-':<4} gold={gold:<4} q={q[:22]:<22} top1={top}")

    print()
    print("== A 组分片 ==")
    for variant, ranks in buckets.items():
        n = len(ranks)
        t1 = sum(1 for r in ranks if r == 1)
        t3 = sum(1 for r in ranks if r and r <= 3)
        print(f"  {variant:4} n={n:<3} top1 {t1}/{n}  top3 {t3}/{n}")

    print()
    print("== B 组：今晚真实问题 ==")
    for q, gold, note in B_CASES:
        rank, hits = run(q, gold)
        top = hits[0].title[:30] if hits else "(空)"
        if gold is None:
            print(f"  ? [unanswerable] top1={top}  ← 人工看是否硬凑")
        else:
            mark = "✓" if rank and rank <= 3 else "✗"
            print(f"  {mark} [answerable]  rank={rank or '-':<4} gold={gold}  top1={top}")


if __name__ == "__main__":
    main()
