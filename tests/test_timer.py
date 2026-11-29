"""照光计时器测试：分段计时、四舍五入入账、配置锁、重复确认与持久化。

直接运行（仓库根目录，Flask 已安装）：
    PYTHONPATH=. python -m unittest tests.test_timer -v
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))

import app.app as web  # noqa: E402


class TimerTest(unittest.TestCase):
    """每个用例使用独立的状态文件与可拨动的假时钟。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="darkroom-timer-")
        self._orig_state_file = web.STATE_FILE
        self._orig_now_ms = web._now_ms
        web.STATE_FILE = Path(self.tmp) / "state.json"
        self.now = 1_700_000_000_000  # 假时钟（毫秒）
        web._now_ms = lambda: self.now
        self.client = web.app.test_client()
        # 基础配置：1x1 相纸，目标 12 秒，遮片 1 盖 A1。
        self._configure(rows=1, cols=1, targets=[12], mask_covers={0: ["A1"]})

    def tearDown(self):
        web.STATE_FILE = self._orig_state_file
        web._now_ms = self._orig_now_ms

    # --- 工具 ---

    def _configure(self, rows, cols, targets, mask_covers):
        data = {"rows": str(rows), "cols": str(cols)}
        for i, t in enumerate(targets):
            data[f"target_{i}"] = str(t)
        for j, cells in mask_covers.items():
            data[f"mask_{j}"] = list(cells)
        return self.client.post("/config", data=data, follow_redirects=True)

    def _start(self, mask=1):
        return self.client.post(
            "/round/start", data={"mask": mask}, follow_redirects=True
        )

    def _pause(self, round_id=1):
        return self.client.post(
            "/round/pause", data={"round_id": round_id}, follow_redirects=True
        )

    def _resume(self, round_id=1):
        return self.client.post(
            "/round/resume", data={"round_id": round_id}, follow_redirects=True
        )

    def _confirm(self, round_id=1):
        return self.client.post(
            "/round/confirm", data={"round_id": round_id}, follow_redirects=True
        )

    def _abandon(self, round_id=1):
        return self.client.post(
            "/round/abandon", data={"round_id": round_id}, follow_redirects=True
        )

    def _status(self):
        resp = self.client.get("/round/status")
        self.assertEqual(resp.status_code, 200)
        return resp.get_json()

    def _state_on_disk(self):
        with open(web.STATE_FILE, encoding="utf-8") as fh:
            return json.load(fh)

    def _logs(self):
        return self._state_on_disk()["logs"]

    def advance(self, ms):
        self.now += ms

    # --- 用例 ---

    def test_segmented_timing_books_only_lamp_on_time(self):
        self._start(mask=1)
        self.advance(1200)
        self._pause()  # 第一段开灯 1.2 秒
        self.advance(60_000)  # 遮光 1 分钟，不计入
        self._resume()
        self.advance(800)
        resp = self._pause()  # 第二段开灯 0.8 秒
        self.assertIn("累计开灯 2.0 秒", resp.get_data(as_text=True))
        info = self._status()["round"]
        self.assertEqual(info["status"], "paused")
        self.assertEqual(info["elapsed_ms"], 2000)
        resp = self._confirm()
        body = resp.get_data(as_text=True)
        self.assertIn("第 1 轮已入账：遮片 1 照 2 秒", body)
        self.assertIn("补照单已更新", body)
        logs = self._logs()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["mask"], 0)
        self.assertEqual(logs[0]["seconds"], 2)
        # 入账与本轮结束一起生效。
        self.assertIsNone(self._status()["round"])
        self.assertIsNone(self._state_on_disk()["round"])

    def test_rounding_half_up(self):
        self._start()
        self.advance(1500)  # 1.5 秒 -> 四舍五入为 2
        self._pause()
        resp = self._confirm()
        self.assertIn("照 2 秒", resp.get_data(as_text=True))
        self.assertEqual(self._logs()[0]["seconds"], 2)

    def test_sub_half_second_confirm_keeps_round_for_more_exposure(self):
        self._start()
        self.advance(400)  # 0.4 秒 -> 舍入为 0
        self._pause()
        resp = self._confirm()
        body = resp.get_data(as_text=True)
        self.assertIn("四舍五入为 0 秒", body)
        self.assertIn("本轮保留", body)
        self.assertEqual(self._logs(), [])
        # 本轮保留供续照：继续照 0.7 秒，累计 1.1 秒后入账 1 秒。
        self._resume()
        self.advance(700)
        self._pause()
        resp = self._confirm()
        self.assertIn("照 1 秒", resp.get_data(as_text=True))
        logs = self._logs()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["seconds"], 1)

    def test_duplicate_confirm_records_single_entry(self):
        self._start()
        self.advance(2000)
        self._pause()
        self._confirm()
        resp = self._confirm()  # 同一轮反复确认
        self.assertIn("没有待确认的轮次", resp.get_data(as_text=True))
        self.assertEqual(len(self._logs()), 1)  # 只记一笔

    def test_confirm_requires_pause_first(self):
        self._start()
        self.advance(2000)
        resp = self._confirm()  # 计时中直接确认
        self.assertIn("请先遮光暂停", resp.get_data(as_text=True))
        self.assertEqual(self._logs(), [])
        self.assertEqual(self._status()["round"]["status"], "running")

    def test_stale_round_confirm_does_not_touch_current_round_or_ledger(self):
        self._start()  # 第 1 轮
        self.advance(2000)
        self._pause()
        self._confirm()  # 入账 2 秒，第 1 轮结束
        self._start()  # 第 2 轮
        self.advance(3000)
        self._pause(round_id=2)
        resp = self._confirm(round_id=1)  # 旧轮次的确认
        self.assertIn("旧轮次的确认无效", resp.get_data(as_text=True))
        self.assertEqual(len(self._logs()), 1)  # 账本不变
        info = self._status()["round"]  # 当前计时不变
        self.assertEqual(info["id"], 2)
        self.assertEqual(info["status"], "paused")
        self.assertEqual(info["elapsed_ms"], 3000)
        resp = self._confirm(round_id=2)  # 当前轮次正常入账
        self.assertIn("照 3 秒", resp.get_data(as_text=True))
        self.assertEqual(len(self._logs()), 2)

    def test_stale_pause_does_not_affect_current_round(self):
        self._start()
        self.advance(1000)
        self._pause()
        self._confirm()  # 第 1 轮入账 1 秒
        self._start()  # 第 2 轮
        self.advance(500)
        resp = self._pause(round_id=1)  # 旧轮次的暂停
        self.assertIn("该轮次已结束", resp.get_data(as_text=True))
        info = self._status()["round"]
        self.assertEqual(info["id"], 2)
        self.assertEqual(info["status"], "running")  # 当前计时不受影响

    def test_config_locked_until_round_ends(self):
        self._start()
        # 改行列：拒绝
        resp = self._configure(rows=2, cols=1, targets=[1, 2], mask_covers={0: ["A1"]})
        self.assertIn("已锁定", resp.get_data(as_text=True))
        self.assertEqual(self._state_on_disk()["rows"], 1)
        # 行列不变但改遮片：拒绝
        resp = self._configure(rows=1, cols=1, targets=[12], mask_covers={1: ["A1"]})
        self.assertIn("已锁定", resp.get_data(as_text=True))
        self.assertEqual(self._state_on_disk()["masks"][0], ["A1"])
        # 行列与遮片不变、只调目标秒数：允许
        resp = self._configure(rows=1, cols=1, targets=[9], mask_covers={0: ["A1"]})
        self.assertIn("设置已更新", resp.get_data(as_text=True))
        self.assertEqual(self._state_on_disk()["targets"], [9])
        # 放弃本轮后解锁
        resp = self._abandon()
        self.assertIn("已解锁", resp.get_data(as_text=True))
        resp = self._configure(rows=2, cols=1, targets=[1, 2], mask_covers={0: ["A1"]})
        self.assertIn("设置已更新", resp.get_data(as_text=True))
        self.assertEqual(self._state_on_disk()["rows"], 2)

    def test_round_survives_restart_and_keeps_counting_by_server_time(self):
        # 计时中“重启容器”：新会话从状态文件恢复，按服务端时间继续累计。
        self._start()
        self.advance(1000)
        self.now += 5_000  # 模拟容器停机 5 秒（灯仍开着，照计）
        fresh_client = web.app.test_client()  # 相当于重启后的新进程会话
        resp = fresh_client.get("/round/status")
        info = resp.get_json()["round"]
        self.assertEqual(info["status"], "running")
        self.assertEqual(info["elapsed_ms"], 6000)
        # 暂停后“重启”：累计不变，可接着操作。
        self.client.post("/round/pause", data={"round_id": 1})
        self.now += 30_000
        info = fresh_client.get("/round/status").get_json()["round"]
        self.assertEqual(info["status"], "paused")
        self.assertEqual(info["elapsed_ms"], 6000)
        resp = fresh_client.post(
            "/round/confirm", data={"round_id": 1}, follow_redirects=True
        )
        self.assertIn("照 6 秒", resp.get_data(as_text=True))
        self.assertEqual(self._logs()[0]["seconds"], 6)

    def test_write_failure_keeps_round_for_retry(self):
        self._start()
        self.advance(2000)
        self._pause()
        orig_save = web.save_state

        def boom(state):
            raise OSError("disk full")

        web.save_state = boom
        try:
            resp = self._confirm()
        finally:
            web.save_state = orig_save
        self.assertIn("入账写入失败", resp.get_data(as_text=True))
        # 本轮保留、账本未变，可重试。
        self.assertEqual(self._logs(), [])
        info = self._status()["round"]
        self.assertIsNotNone(info)
        self.assertEqual(info["status"], "paused")
        resp = self._confirm()
        self.assertIn("照 2 秒", resp.get_data(as_text=True))
        self.assertEqual(len(self._logs()), 1)

    def test_only_one_round_at_a_time_and_empty_mask_rejected(self):
        resp = self._start()
        self.assertIn("开灯计时中", resp.get_data(as_text=True))
        resp = self._start()
        self.assertIn("一次只计一轮", resp.get_data(as_text=True))
        self._abandon()
        resp = self._start(mask=3)  # 遮片 3 未定义露出格子
        self.assertIn("未定义露出格子", resp.get_data(as_text=True))
        self.assertIsNone(self._status()["round"])

    def test_index_shows_timer_status_and_lock_hint(self):
        resp = self.client.get("/")
        body = resp.get_data(as_text=True)
        self.assertIn("照光计时器", body)
        self.assertIn("当前没有进行中的轮次", body)
        self._start()
        resp = self.client.get("/")
        body = resp.get_data(as_text=True)
        self.assertIn("开灯计时中", body)
        self.assertIn("已锁定", body)


if __name__ == "__main__":
    unittest.main()
