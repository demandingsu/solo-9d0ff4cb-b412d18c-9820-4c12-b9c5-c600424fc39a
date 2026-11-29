"""Flask 路由层测试：配置保存、登记实照、无解撤单、撤销记录与超目标标记。

直接运行（仓库根目录，Flask 已安装）：
    PYTHONPATH=app python -m unittest tests.test_app -v
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))

os.environ.setdefault(
    "STATE_FILE", os.path.join(tempfile.mkdtemp(prefix="darkroom-test-"), "state.json")
)

from app.app import app  # noqa: E402


class WebFlowTest(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        # 每个用例从干净状态开始。
        self.client.post("/logs/reset", follow_redirects=True)

    def _configure(self, rows, cols, targets, mask_covers):
        # Werkzeug 支持同一字段传列表，等价于复选框多选。
        data = {"rows": str(rows), "cols": str(cols)}
        for i, t in enumerate(targets):
            data[f"target_{i}"] = str(t)
        for j, cells in mask_covers.items():
            data[f"mask_{j}"] = list(cells)
        return self.client.post("/config", data=data, follow_redirects=True)

    def test_config_generates_plan_page(self):
        resp = self._configure(
            2, 2, [5, 3, 0, 0], {0: ["A1"], 1: ["A1", "A2"]}
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn("补照单", body)
        self.assertIn("遮片 1", body)
        self.assertIn("遮片 2", body)
        # 目标 A1=5、A2=3，遮片2(A1+A2) 照3 + 遮片1(A1) 照2，共 2 次。
        self.assertIn("最少 2 次照光", body)

    def test_invalid_target_rejected(self):
        resp = self._configure(2, 1, [13, 1], {0: ["A1"]})
        body = resp.get_data(as_text=True)
        self.assertIn("目标秒数须在 0 到 12 之间", body)

    def test_invalid_grid_size_rejected(self):
        resp = self._configure(5, 1, [1] * 5, {})
        body = resp.get_data(as_text=True)
        self.assertIn("行列数均须在 1 到 4 之间", body)

    def test_log_overexposure_marks_cell_and_pulls_plan(self):
        # 2 行 1 列：格子编号为 A1、B1。
        self._configure(2, 1, [4, 4], {0: ["A1"], 1: ["B1"]})
        # 表单遮片编号为 1 基：1 号遮片盖 A1，照 5 秒超过其目标 4 秒。
        resp = self.client.post(
            "/logs", data={"mask": 1, "seconds": 5}, follow_redirects=True
        )
        body = resp.get_data(as_text=True)
        self.assertIn("无解", body)
        self.assertIn("超目标", body)
        self.assertIn("A1", body)
        # 实照记录保留。
        self.assertIn("实照记录", body)
        self.assertIn("5 秒", body)

    def test_delete_log_restores_feasible_plan(self):
        self._configure(2, 1, [4, 4], {0: ["A1"], 1: ["B1"]})
        self.client.post(
            "/logs", data={"mask": 1, "seconds": 5}, follow_redirects=True
        )
        # 首条记录 id 为 1，撤销后应恢复可行方案。
        resp = self.client.post("/logs/1/delete", follow_redirects=True)
        body = resp.get_data(as_text=True)
        self.assertNotIn("无解：已撤下旧补照单", body)
        self.assertIn("补照单", body)

    def test_grid_resize_rebuilds_cells(self):
        resp = self._configure(3, 3, [1] * 9, {0: ["A1", "A2", "B1"]})
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn("C3", body)
        self.assertNotIn("D1", body)

    def test_noninteger_seconds_rejected(self):
        self._configure(1, 1, [4], {0: ["A1"]})
        resp = self.client.post(
            "/logs", data={"mask": 1, "seconds": 0}, follow_redirects=True
        )
        self.assertIn("每次照光须为正整数秒", resp.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
