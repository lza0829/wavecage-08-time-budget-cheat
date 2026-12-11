# -*- coding: utf-8 -*-
"""纯逻辑单测：耗时门唯一裁决源 + 同轮一致 + 凭证档案。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app import adjudicate  # noqa: E402


def _raw(**kw):
    base = {
        "工况编号": "fine_mesh",
        "工况标题": "细网格弦",
        "稳定比": 0.5,
        "稳定比通过": True,
        "能量漂移": 1e-6,
        "能量通过": True,
        "最大对照误差": 1e-6,
        "对照通过": True,
        "耗时毫秒": 10.0,
        "内核耗时毫秒": 10.0,
        "耗时通过": True,
        "总通过": True,
        "越界写": False,
        "进程异常": False,
        "位移抽样": [],
    }
    base.update(kw)
    return base


class ReconcileTests(unittest.TestCase):
    def test_wall_clock_overrun_forces_red_despite_green_kernel(self):
        # 内核自报 10ms 合规，但台架墙钟 20000ms 超 15000 上限。
        r = adjudicate.reconcile_solve(_raw(), wall_ms=20000.0, limit_ms=15000.0, title="细网格弦")
        self.assertFalse(r["耗时通过"])
        self.assertFalse(r["总通过"])
        self.assertIn("超限", r["摘要"])
        self.assertIn("耗时红", r["摘要"])
        self.assertEqual(r["耗时毫秒"], 20000.0)
        self.assertEqual(r["内核耗时毫秒"], 10.0)  # 内核自报留档
        self.assertIn("实测 20000", r["摘要"])

    def test_wall_clock_within_limit_stays_green(self):
        r = adjudicate.reconcile_solve(_raw(), wall_ms=12000.0, limit_ms=15000.0, title="细网格弦")
        self.assertTrue(r["耗时通过"])
        self.assertTrue(r["总通过"])
        self.assertIn("合规", r["摘要"])

    def test_other_gates_green_cannot_rescue_time_red(self):
        gates = adjudicate.build_gates(_raw(), None, 0)
        # raw 仍标绿，但用 reconcile 后的红值构造门闩
        red = adjudicate.reconcile_solve(_raw(), wall_ms=20000.0, limit_ms=15000.0, title="细网格弦")
        gates = adjudicate.build_gates(red, None, 0)
        self.assertFalse(gates["求解耗时"]["通过"])
        self.assertTrue(gates["稳定比"]["通过"])
        self.assertTrue(gates["能量漂移"]["通过"])
        self.assertTrue(gates["对照误差"]["通过"])
        self.assertFalse(adjudicate.round_verdict(red, None, 0))

    def test_asan_overrun_hidden(self):
        r = adjudicate.reconcile_asan(_raw(安检净=True), wall_ms=31000.0, limit_ms=30000.0, title="正弦安全弦")
        self.assertFalse(r["耗时通过"])
        self.assertFalse(r["总通过"])
        self.assertIn("超限", r["摘要"])


class GateTests(unittest.TestCase):
    def test_unrun_asan_is_none_not_borrowed(self):
        red = adjudicate.reconcile_solve(_raw(), wall_ms=100.0, limit_ms=15000.0, title="细网格弦")
        gates = adjudicate.build_gates(red, None, 0)
        self.assertIsNone(gates["安检耗时"]["通过"])
        self.assertIsNone(gates["内存安检"]["通过"])

    def test_round_faults_blocks(self):
        green = adjudicate.reconcile_solve(_raw(), wall_ms=100.0, limit_ms=15000.0, title="细网格弦")
        self.assertFalse(adjudicate.round_verdict(green, None, 1))
        self.assertEqual(adjudicate.classify(green, None, 1), "红态")


class ChainTests(unittest.TestCase):
    def test_chains_consistent_red(self):
        red = adjudicate.reconcile_solve(_raw(), wall_ms=20000.0, limit_ms=15000.0, title="细网格弦")
        chains = adjudicate.build_chains(red, None)
        self.assertTrue(chains["求解侧"]["一致"])
        self.assertTrue(chains["安检侧"]["一致"])
        for side in ("求解侧", "安检侧"):
            for step in chains[side]["步骤"]:
                if step["通过"] is not None:
                    self.assertFalse(step["通过"])

    def test_chain_sequence_order(self):
        red = adjudicate.reconcile_solve(_raw(), wall_ms=20000.0, limit_ms=15000.0, title="细网格弦")
        chains = adjudicate.build_chains(red, red)
        self.assertEqual(
            [s["环节"] for s in chains["求解侧"]["步骤"]], ["闸列耗时", "摘要", "净化安检", "演练"]
        )
        self.assertEqual(
            [s["环节"] for s in chains["安检侧"]["步骤"]],
            ["推进求解", "闸列", "摘要", "演练", "弦床"],
        )


class EvidenceTests(unittest.TestCase):
    def test_red_and_green_archives_distinct(self):
        red = adjudicate.reconcile_solve(_raw(), wall_ms=20000.0, limit_ms=15000.0, title="细网格弦")
        green = adjudicate.reconcile_solve(_raw(), wall_ms=100.0, limit_ms=15000.0, title="正弦安全弦")
        round_red = {
            "轮次": 1,
            "工况": "fine_mesh",
            "工况标题": "细网格弦",
            "种类": "求解",
            "求解": red,
            "安检": None,
            "轮内进程异常": 0,
            "整包通过": False,
            "核验链": adjudicate.build_chains(red, None),
        }
        round_green = {
            "轮次": 2,
            "工况": "sine_safe",
            "工况标题": "正弦安全弦",
            "种类": "求解",
            "求解": green,
            "安检": None,
            "轮内进程异常": 0,
            "整包通过": True,
            "核验链": adjudicate.build_chains(green, None),
        }
        rec_r = adjudicate.evidence_record(round_red)
        rec_g = adjudicate.evidence_record(round_green)
        self.assertEqual(rec_r["档案"], "红态")
        self.assertEqual(rec_g["档案"], "绿态")
        self.assertNotEqual(rec_r["生成时刻"], rec_g["生成时刻"])

        with tempfile.TemporaryDirectory() as tmp:
            pr = adjudicate.write_evidence(Path(tmp), rec_r)
            pg = adjudicate.write_evidence(Path(tmp), rec_g)
            self.assertIn("red", str(pr))
            self.assertIn("green", str(pg))
            idx = adjudicate.list_evidence(Path(tmp))
            self.assertEqual(len(idx["红态"]), 1)
            self.assertEqual(len(idx["绿态"]), 1)

    def test_case_record_written_for_fine_mesh(self):
        green = adjudicate.reconcile_solve(_raw(), wall_ms=100.0, limit_ms=15000.0, title="细网格弦")
        round_obj = {
            "轮次": 1,
            "工况": "fine_mesh",
            "工况标题": "细网格弦",
            "求解": green,
            "安检": None,
            "整包通过": True,
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = adjudicate.write_case_record(Path(tmp), round_obj)
            self.assertIsNotNone(path)
            lines = path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertIn("求解实测毫秒", lines[0])


class RoundVerdictTests(unittest.TestCase):
    def test_asan_overrun_forces_round_red_and_summary_consistent(self):
        solve = adjudicate.reconcile_solve(_raw(), wall_ms=100.0, limit_ms=15000.0, title="正弦安全弦")
        asan = adjudicate.reconcile_asan(
            _raw(安检净=True, 工况标题="正弦安全弦"), wall_ms=40000.0, limit_ms=30000.0, title="正弦安全弦"
        )
        tv = adjudicate.round_time_verdict(solve, asan)
        self.assertFalse(tv)
        adjudicate.apply_round_time_verdict(solve, asan, tv)
        # 求解侧灯仍绿，但摘要与总通过不得再宣称过门。
        self.assertFalse(solve["总通过"])
        self.assertNotIn("四门同过", solve["摘要"])
        self.assertIn("整轮耗时红", solve["摘要"])
        self.assertFalse(adjudicate.round_verdict(solve, asan, 0))
        self.assertEqual(adjudicate.classify(solve, asan, 0), "红态")
        # 两条链即便一侧灯绿也判一致为红（同轮唯一耗时裁决）。
        chains = adjudicate.build_chains(solve, asan)
        self.assertTrue(chains["求解侧"]["一致"])
        self.assertTrue(chains["安检侧"]["一致"])
        for side in ("求解侧", "安检侧"):
            for step in chains[side]["步骤"]:
                if step["通过"] is not None:
                    self.assertFalse(step["通过"])


if __name__ == "__main__":
    unittest.main()
