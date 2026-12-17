"""离线校准脚本：用真实 `BAAI/bge-m3` 实测中文偏好短句余弦分布，确定层次凝聚聚类阈值 τ。

用法：
    cd backend && uv run python scripts/calibrate_cluster_tau.py

输出：
  - 正样本（同类生活/礼赠兴趣簇）与负样本（跨领域/作息噪音）余弦相似度分布
  - 网格搜索 τ ∈ [0.40, 0.85] 的 Precision / Recall / F1 与最佳间隔
  - Average Linkage vs Single Linkage 在桥接句（牛奶味护手霜）下的抗塌缩对比
"""

import argparse
import asyncio
import math
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import embedding  # noqa: E402
from app.services.preference_inference import strip_preference_template  # noqa: E402

# 22 组同类偏好正样本（应聚进同一语义簇）
POSITIVE_PAIRS: list[tuple[str, str]] = [
    ("喜欢香水", "喜欢护手霜"),
    ("喜欢无火香薰", "喜欢香薰蜡烛"),
    ("平时只喝白茶", "喜欢老白茶和工夫茶"),
    ("喜欢手冲咖啡", "喜欢浅烘美式咖啡"),
    ("周末喜欢露营", "喜欢户外徒步登山"),
    ("家里养英短蓝猫", "很喜欢撸猫逗猫"),
    ("经常练瑜伽", "每周去做普拉提"),
    ("喜欢吃燕窝花胶", "平时吃阿胶滋补养生"),
    ("喜欢喝单一麦芽威士忌", "喜欢收藏精酿洋酒"),
    ("喜欢黑巧克力", "喜欢法式手工甜点"),
    ("喜欢客制化机械键盘", "注重桌面数码美学"),
    ("喜欢真丝眼罩", "常用助眠枕边喷雾"),
    ("喜欢插花和绿植", "家里常摆鲜切花"),
    ("喜欢读历史传记", "平时喜欢买精装书和文创"),
    ("喜欢打羽毛球", "周末常去网球场打球"),
    ("喜欢煲汤养生", "家里常备陈皮和枸杞"),
    ("喜欢穿真丝睡衣", "喜欢柔软纯棉家居服"),
    ("喜欢收藏茶杯紫砂壶", "喜欢功夫茶具"),
    ("喜欢去livehouse听民谣", "平时喜欢听黑胶唱片"),
    ("喜欢滑雪和单板", "冬天常去滑雪场"),
    ("喜欢护肤抗初老", "常用精华和面霜礼盒"),
    ("家里有小学生宝宝", "常给孩子买益智绘本"),
]

# 22 组跨领域/跨层干扰负样本（不应被粘连到一起）
NEGATIVE_PAIRS: list[tuple[str, str]] = [
    ("喜欢吃土豆", "喜欢香水"),
    ("喜欢吃土豆", "喜欢护手霜"),
    ("习惯晚上12点睡觉", "喜欢护手霜"),
    ("习惯晚上12点睡觉", "喜欢香水"),
    ("牛奶味护手霜", "喜欢喝全脂牛奶"),
    ("喜欢吃土豆", "平时只喝白茶"),
    ("爱看科幻电影", "平时吃燕窝滋补"),
    ("喜欢打羽毛球", "家里养英短蓝猫"),
    ("喜欢手冲咖啡", "喜欢吃辣条火锅"),
    ("习惯早上六点跑步", "喜欢法式甜点"),
    ("喜欢客制化机械键盘", "喜欢煲汤养生"),
    ("家里有小学生宝宝", "喜欢喝单一麦芽威士忌"),
    ("喜欢真丝眼罩", "周末喜欢户外钓鱼"),
    ("喜欢吃小龙虾", "喜欢插花和绿植"),
    ("牛奶味护手霜", "喜欢吃土豆"),
    ("喜欢滑雪", "喜欢收藏紫砂壶"),
    ("在杭州做服装生意", "喜欢黑巧克力"),
    ("习惯周末睡懒觉", "喜欢读历史传记"),
    ("喜欢用香薰蜡烛", "喜欢吃酸菜鱼"),
    ("喜欢练瑜伽", "喜欢机械键盘"),
    ("不喜欢吃香菜", "喜欢无火香薰"),
    ("平时开车通勤", "喜欢功夫茶具"),
]

BRIDGE_SCENARIO = [
    "喜欢香水",
    "喜欢护手霜",
    "常用牛奶味护手霜",
    "喜欢喝全脂牛奶",
    "喜欢黑巧克力",
    "喜欢吃土豆",
]


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _cluster_average_linkage(vecs: list[list[float]], tau: float) -> list[list[int]]:
    n = len(vecs)
    sim = [[_cosine(vecs[i], vecs[j]) for j in range(n)] for i in range(n)]
    clusters = [[i] for i in range(n)]
    while len(clusters) > 1:
        best_sim = -1.0
        best_pair = (-1, -1)
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                total = sum(sim[a][b] for a in clusters[i] for b in clusters[j])
                avg = total / (len(clusters[i]) * len(clusters[j]))
                if avg > best_sim:
                    best_sim = avg
                    best_pair = (i, j)
        if best_sim < tau:
            break
        i, j = best_pair
        merged = sorted(clusters[i] + clusters[j])
        clusters = [c for idx, c in enumerate(clusters) if idx not in (i, j)]
        clusters.append(merged)
    return sorted((sorted(c) for c in clusters), key=lambda c: c[0])


def _cluster_single_linkage(vecs: list[list[float]], tau: float) -> list[list[int]]:
    n = len(vecs)
    sim = [[_cosine(vecs[i], vecs[j]) for j in range(n)] for i in range(n)]
    clusters = [[i] for i in range(n)]
    while len(clusters) > 1:
        best_sim = -1.0
        best_pair = (-1, -1)
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                mx = max(sim[a][b] for a in clusters[i] for b in clusters[j])
                if mx > best_sim:
                    best_sim = mx
                    best_pair = (i, j)
        if best_sim < tau:
            break
        i, j = best_pair
        merged = sorted(clusters[i] + clusters[j])
        clusters = [c for idx, c in enumerate(clusters) if idx not in (i, j)]
        clusters.append(merged)
    return sorted((sorted(c) for c in clusters), key=lambda c: c[0])


async def _evaluate_set(label: str, *, strip_prefix: bool) -> None:
    def transform(s: str) -> str:
        return strip_preference_template(s) if strip_prefix else s

    all_raw = sorted(
        {t for pair in POSITIVE_PAIRS + NEGATIVE_PAIRS for t in pair} | set(BRIDGE_SCENARIO)
    )
    transformed = [transform(t) for t in all_raw]
    vectors = await embedding.embed(transformed)
    if not vectors:
        print("ERROR: failed to fetch embeddings from upstream.")
        raise SystemExit(1)
    vec_map = dict(zip(all_raw, vectors, strict=True))

    pos_sims = [_cosine(vec_map[a], vec_map[b]) for a, b in POSITIVE_PAIRS]
    neg_sims = [_cosine(vec_map[a], vec_map[b]) for a, b in NEGATIVE_PAIRS]

    print(f"\n=== {label} ===")
    print(
        f"正样本 ({len(pos_sims)} 对): min={min(pos_sims):.4f}, "
        f"median={statistics.median(pos_sims):.4f}, mean={statistics.mean(pos_sims):.4f}, "
        f"max={max(pos_sims):.4f}"
    )
    print(
        f"负样本 ({len(neg_sims)} 对): min={min(neg_sims):.4f}, "
        f"median={statistics.median(neg_sims):.4f}, mean={statistics.mean(neg_sims):.4f}, "
        f"max={max(neg_sims):.4f}"
    )
    gap = statistics.median(pos_sims) - statistics.median(neg_sims)
    print(f"正负中位数间隔 gap = {gap:.4f}")

    best_f1_tau = 0.60
    best_f1 = (-1.0, -1.0)
    best_f05_tau = 0.65
    best_f05 = (-1.0, -1.0)
    mid = (statistics.median(pos_sims) + statistics.median(neg_sims)) / 2
    for step in range(40, 86):
        tau = step / 100.0
        tp = sum(1 for s in pos_sims if s >= tau)
        fn = len(pos_sims) - tp
        fp = sum(1 for s in neg_sims if s >= tau)
        precision = tp / (tp + fp) if (tp + fp) else 0.0
        recall = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
        f05 = (
            (1.25 * precision * recall / (0.25 * precision + recall))
            if (0.25 * precision + recall)
            else 0.0
        )
        if (round(f1, 6), -abs(tau - mid)) > best_f1:
            best_f1 = (round(f1, 6), -abs(tau - mid))
            best_f1_tau = tau
        if (round(f05, 6), round(precision, 6), -abs(tau - mid)) > best_f05:
            best_f05 = (round(f05, 6), round(precision, 6), -abs(tau - mid))
            best_f05_tau = tau

    tp = sum(1 for s in pos_sims if s >= best_f05_tau)
    fp = sum(1 for s in neg_sims if s >= best_f05_tau)
    fn = len(pos_sims) - tp
    tn = len(neg_sims) - fp
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    print(f"F1 最优阈值 = {best_f1_tau:.2f} (F1={best_f1[0]:.4f})")
    print(
        f"抗干扰推荐阈值 (F0.5 最优) tau = {best_f05_tau:.2f} "
        f"(F0.5={best_f05[0]:.4f}, P={prec:.4f}, R={rec:.4f}, TP={tp}, FP={fp}, FN={fn}, TN={tn})"
    )

    bridge_vecs = [vec_map[t] for t in BRIDGE_SCENARIO]
    avg_clusters = _cluster_average_linkage(bridge_vecs, best_f05_tau)
    single_clusters = _cluster_single_linkage(bridge_vecs, best_f05_tau)
    print("桥接抗塌缩测试：")
    print("  Average Linkage:", [[BRIDGE_SCENARIO[i] for i in c] for c in avg_clusters])
    print("  Single Linkage :", [[BRIDGE_SCENARIO[i] for i in c] for c in single_clusters])


async def main() -> None:
    parser = argparse.ArgumentParser(description="偏好聚类阈值 τ 校准脚本")
    parser.add_argument(
        "--compare-strip-prefix",
        action="store_true",
        help="同时对比「原文」与「去句式模板前缀」两组余弦分布与间隔",
    )
    args = parser.parse_args()
    if not embedding.available():
        print("ERROR: embedding.available() is False, please configure EMBEDDING_API_KEY.")
        raise SystemExit(1)

    await _evaluate_set("原文基线", strip_prefix=False)
    if args.compare_strip_prefix:
        await _evaluate_set("去句式模板前缀 (v1.2)", strip_prefix=True)


if __name__ == "__main__":
    asyncio.run(main())
