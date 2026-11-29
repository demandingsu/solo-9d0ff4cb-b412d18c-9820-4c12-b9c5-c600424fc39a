"""solver 单元测试：重点覆盖遮片重叠与实照后无解两类场景。

直接运行：python -m unittest tests.test_solver -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir, "app"))

from solver import solve


class SolverTest(unittest.TestCase):
    def test_basic_min_steps_with_disjoint_masks(self):
        # 2x2，遮片1 盖 A、B，遮片2 盖 C；D 目标为 0。两块互不重叠，2 次完成。
        targets = [3, 3, 2, 0]
        masks = [[0, 1], [2], [], [], [], [], [], []]
        result = solve(targets, masks, [])
        self.assertTrue(result["feasible"])
        steps = {(s["mask"], s["seconds"]) for s in result["steps"]}
        # 遮片1 照 3 秒让 A、B 各得 3；遮片2 照 2 秒补 C 格。
        self.assertEqual(steps, {(0, 3), (1, 2)})
        self.assertEqual(len(result["steps"]), 2)

    def test_overlapping_masks_min_steps(self):
        # A、B 两格，遮片1只盖A、遮片2盖A+B（重叠在A）。
        # 目标 A=5, B=3 -> 遮片2照3 + 遮片1照2，2 次且唯一可行。
        targets = [5, 3]
        masks = [[0], [0, 1], [], [], [], [], [], []]
        result = solve(targets, masks, [])
        self.assertTrue(result["feasible"])
        steps = {(s["mask"], s["seconds"]) for s in result["steps"]}
        self.assertEqual(steps, {(0, 2), (1, 3)})

    def test_overlapping_prefers_fewer_shots(self):
        # 三块遮片都盖同一格，目标 6：应一次照 6 秒，而不是拆成多次。
        targets = [6]
        masks = [[0], [0], [0], [], [], [], [], []]
        result = solve(targets, masks, [])
        self.assertTrue(result["feasible"])
        self.assertEqual(len(result["steps"]), 1)
        self.assertEqual(result["steps"][0]["seconds"], 6)

    def test_zero_target_cell_forbids_covering_masks(self):
        # 格子 B 目标 0：任何盖 B 的遮片都不能用；只能用只盖 A 的遮片。
        targets = [4, 0]
        masks = [[0, 1], [0], [], [], [], [], [], []]
        result = solve(targets, masks, [])
        self.assertTrue(result["feasible"])
        self.assertEqual(result["steps"], [{"mask": 1, "seconds": 4}])

    def test_no_solution_when_target_not_constructible(self):
        # 两块遮片都同时盖 A、B，目标不同则永远无解（无超照）。
        targets = [3, 5]
        masks = [[0, 1], [0, 1], [], [], [], [], []]
        result = solve(targets, masks, [])
        self.assertFalse(result["feasible"])
        self.assertEqual(result["steps"], [])
        self.assertEqual(result["overexposed"], [])
        self.assertIn("无解", result["reason"])

    def test_feasible_plan_then_logged_overexposure_is_infeasible(self):
        # 初始方案可行；登记一次过量实照后 A 超目标，必须判无解并保留记录语义。
        targets = [4, 4]
        masks = [[0], [1], [], [], [], [], [], []]
        first = solve(targets, masks, [])
        self.assertTrue(first["feasible"])

        applied = [(0, 5)]  # A 实照 5 秒，超过目标 4
        result = solve(targets, masks, applied)
        self.assertFalse(result["feasible"])
        self.assertEqual(result["overexposed"], [0])
        self.assertEqual(result["remaining"], [-1, 4])
        self.assertIn("超过目标", result["reason"])

    def test_feasible_plan_then_logged_infeasible_without_overexposure(self):
        # 不超目标但剩余量无法用遮片组合凑出：同样无解，且不标超照。
        # 两块遮片都同时盖 A、B；A 照过头不可行，先让 B 被单独照掉一部分，
        # 使剩余 (4,3) 不相等且无遮片能只补其中一格。
        targets = [5, 5]
        masks = [[0, 1], [1], [], [], [], [], [], []]
        applied = [(1, 2)]  # 只盖 B 的遮片照 2 秒 -> 剩余 (5, 3)
        result = solve(targets, masks, applied)
        self.assertFalse(result["feasible"])
        self.assertEqual(result["overexposed"], [])
        self.assertEqual(result["remaining"], [5, 3])

    def test_remaining_plan_after_partial_logging(self):
        # 部分实照后，补照单只补剩余量，次数仍最少。
        targets = [5, 3]
        masks = [[0], [0, 1], [], [], [], [], [], []]
        applied = [(1, 1)]  # A、B 各得 1 秒 -> 剩余 (4, 2)
        result = solve(targets, masks, applied)
        self.assertTrue(result["feasible"])
        # 遮片2(A+B) 照 2 -> 剩余 A=2；遮片1(A) 照 2 补齐。
        steps = {(s["mask"], s["seconds"]) for s in result["steps"]}
        self.assertEqual(steps, {(0, 2), (1, 2)})
        self.assertEqual(result["remaining"], [4, 2])

    def test_already_complete_returns_empty_plan(self):
        targets = [3, 3]
        masks = [[0, 1], [], [], [], [], [], [], []]
        result = solve(targets, masks, [(0, 3)])
        self.assertTrue(result["feasible"])
        self.assertEqual(result["steps"], [])
        self.assertEqual(result["remaining"], [0, 0])

    def test_multiple_logs_same_mask_merge_semantics(self):
        # 同一遮片登记两次（共 4 秒），剩余仍可由该遮片一次补 2 秒完成。
        targets = [6]
        masks = [[0], [], [], [], [], [], [], []]
        result = solve(targets, masks, [(0, 3), (0, 1)])
        self.assertTrue(result["feasible"])
        self.assertEqual(result["steps"], [{"mask": 0, "seconds": 2}])

    def test_full_4x4_grid_eight_masks(self):
        # 4x4 全格、8 块遮片的规模冒烟测试：单遮片覆盖全部时一次完成。
        targets = [7] * 16
        masks = [list(range(16))] + [[] for _ in range(7)]
        result = solve(targets, masks, [])
        self.assertTrue(result["feasible"])
        self.assertEqual(result["steps"], [{"mask": 0, "seconds": 7}])


if __name__ == "__main__":
    unittest.main()
