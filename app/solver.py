"""暗房补照求解器（纯标准库）。

问题模型：
- 相纸分成 rows*cols 格（至多 4x4），每格有目标秒数 t[i]（0..12 的整数）。
- 至多 8 块遮片，每块遮片露出若干格子；用一块遮片照整秒数 s>=1 时，
  它露出的每一格都累加 s 秒。
- 已实照记录为 (mask_index, seconds) 序列，每格已获得曝光 a[i]。
- 求剩余 r[i] = t[i] - a[i] 下，照光次数（步数）最少的补照方案，
  使每格最终曝光恰好等于目标。同一遮片在最优方案里只需使用一次
  （两次 s1,s2 可合并为 s1+s2 且步数更少），因此对遮片子集按子集
  大小枚举，对每个子集用带回溯的整数可行性检查，首个可行子集即最优。
"""

from itertools import combinations

MAX_GRID = 4
MAX_MASK = 8
MAX_TARGET = 12


def solve(targets, masks, applied):
    """计算最少次数的补照单。

    参数:
        targets: 长度 n 的列表，每格目标秒数（整数 0..12）。
        masks:   长度 m(<=8) 的列表，每项为该遮片露出格子的索引集合/列表。
        applied: 已实照记录列表，每项为 (mask_index, seconds)。

    返回 dict:
        feasible:      是否存在恰好达标的方案
        steps:         可行时为 [{mask, seconds}]，按遮片编号排序；不可行为 []
        remaining:     每格剩余需补秒数（可能为负）
        overexposed:   已超过目标的格子索引列表
        reason:        不可行时的中文原因
    """
    n = len(targets)
    remaining = list(targets)
    for mask_idx, seconds in applied:
        if not (0 <= mask_idx < len(masks)):
            raise ValueError(f"实照记录引用了不存在的遮片 {mask_idx}")
        for cell in masks[mask_idx]:
            remaining[cell] -= seconds

    overexposed = [i for i, r in enumerate(remaining) if r < 0]
    if overexposed:
        return {
            "feasible": False,
            "steps": [],
            "remaining": remaining,
            "overexposed": overexposed,
            "reason": "已有格子实照秒数超过目标，不可能恰好达标。",
        }

    # 全部达标：无需补照。
    if all(r == 0 for r in remaining):
        return {
            "feasible": True,
            "steps": [],
            "remaining": remaining,
            "overexposed": [],
            "reason": "",
        }

    # 空遮片对任何格子无贡献，不参与方案。
    usable = [
        (j, frozenset(masks[j]))
        for j in range(len(masks))
        if masks[j]
    ]

    def feasible_subset(subset):
        """subset 为 (mask_idx, cover_set) 列表。

        返回 None 表示该子集无法凑出 remaining；否则返回
        {mask_idx: seconds} 的非负整数解（参与的遮片秒数均 >=1）。
        """
        # 快速排除：任一仍需补光的格子不被该子集覆盖 -> 不可行。
        uncovered = {i for i, r in enumerate(remaining) if r > 0}
        for _, cover in subset:
            uncovered -= cover
        if uncovered:
            return None

        assignment = {}

        def dfs(k, rem):
            if k == len(subset):
                return all(x == 0 for x in rem)
            idx, cover = subset[k]

            # 该遮片覆盖的格子里若有已补齐的（rem=0），它不能再用。
            if any(rem[c] == 0 for c in cover):
                assignment[idx] = 0
                if dfs(k + 1, rem):
                    return True
                del assignment[idx]
                return False

            # 上界：不能把任何覆盖格照过目标。
            upper = min(rem[c] for c in cover)
            if upper <= 0:
                return False

            # 剪枝：当前遮片及其后缀遮片都覆盖不到的正 rem 格，永远补不齐。
            reachable = set(cover)
            for _, cv in subset[k + 1:]:
                reachable |= cv
            if any(r > 0 and c not in reachable for c, r in enumerate(rem)):
                return False

            for s in range(1, upper + 1):
                assignment[idx] = s
                nxt = list(rem)
                for c in cover:
                    nxt[c] -= s
                if dfs(k + 1, nxt):
                    return True
            assignment.pop(idx, None)
            return False

        if dfs(0, list(remaining)):
            return dict(assignment)
        return None

    # 按所用遮片数从小到大枚举；首个可行子集即照光次数最少的方案。
    for k in range(1, len(usable) + 1):
        for subset in combinations(usable, k):
            assignment = feasible_subset(list(subset))
            if assignment is not None:
                steps = [
                    {"mask": idx, "seconds": secs}
                    for idx, secs in sorted(assignment.items())
                    if secs > 0
                ]
                return {
                    "feasible": True,
                    "steps": steps,
                    "remaining": remaining,
                    "overexposed": [],
                    "reason": "",
                }

    return {
        "feasible": False,
        "steps": [],
        "remaining": remaining,
        "overexposed": [],
        "reason": "现有遮片无法组合出各格恰好达标的曝光量（无解）。",
    }
