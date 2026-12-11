# -*- coding: utf-8 -*-
from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import adjudicate


@dataclass
class Stats:
    solve_count: int = 0
    asan_count: int = 0
    drill_count: int = 0
    process_faults: int = 0
    last_solve_ms: float = 0.0
    last_asan_ms: float = 0.0
    last_solve_verdict: bool | None = None
    last_asan_verdict: bool | None = None


@dataclass
class WaveWorkspace:
    root: Path
    stats: Stats = field(default_factory=Stats)
    _last_solve: dict[str, Any] | None = None
    _last_asan: dict[str, Any] | None = None
    _bin_normal: Path | None = None
    _bin_asan: Path | None = None
    _built: bool = False
    rounds: list[dict[str, Any]] = field(default_factory=list)
    last_round: dict[str, Any] | None = None
    last_red_round: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        self.root = Path(self.root)
        self.data = self.root / "data-run"
        self.data.mkdir(parents=True, exist_ok=True)
        self.cpp = self.root / "cpp"
        self.build_n = self.cpp / "build-normal"
        self.build_a = self.cpp / "build-asan"

    def ensure_builds(self) -> dict[str, bool]:
        self._bin_normal = self.build_n / "wavecage_run"
        self._bin_asan = self.build_a / "wavecage_run"
        # 已构建且产物存在则不再重复 configure/build（构建在计时之外）。
        if self._built and self._bin_normal.exists() and self._bin_asan.exists():
            return {"普通编译": True, "净化编译": True}
        ok_n = self._cmake_build(self.build_n, asan=False)
        ok_a = self._cmake_build(self.build_a, asan=True)
        self._built = bool(ok_n and ok_a)
        return {"普通编译": ok_n, "净化编译": ok_a}

    def _cmake_build(self, build_dir: Path, asan: bool) -> bool:
        build_dir.mkdir(parents=True, exist_ok=True)
        bin_path = build_dir / "wavecage_run"
        cmake = [
            "cmake",
            "-S",
            str(self.cpp),
            "-B",
            str(build_dir),
            f"-DWAVECAGE_ASAN={'ON' if asan else 'OFF'}",
        ]
        r1 = subprocess.run(cmake, capture_output=True, text=True)
        if r1.returncode != 0:
            return False
        r2 = subprocess.run(
            ["cmake", "--build", str(build_dir), "-j"],
            capture_output=True,
            text=True,
        )
        return r2.returncode == 0 and bin_path.exists()

    def tool_status(self) -> dict[str, bool]:
        def _ok(cmd: list[str]) -> bool:
            try:
                return subprocess.run(cmd, capture_output=True, text=True).returncode == 0
            except OSError:
                return False

        built = self.ensure_builds()
        return {
            "编译器": _ok(["g++", "--version"]),
            "构建器": _ok(["cmake", "--version"]),
            "普通二进制": built["普通编译"],
            "净化二进制": built["净化编译"],
        }

    def _parse_kv(self, text: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for line in text.splitlines():
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
        disp = out.get("位移表", "")
        samples: list[dict[str, Any]] = []
        if disp:
            vals = [float(x) for x in disp.split(",") if x != ""]
            # sample up to 24 points evenly
            n = len(vals)
            step = max(1, n // 24)
            for i in range(0, n, step):
                samples.append({"序号": i, "位移": round(vals[i], 8)})
        yes = lambda s: s == "是"
        return {
            "工况编号": out.get("工况编号", ""),
            "工况标题": out.get("工况标题", ""),
            "总通过": yes(out.get("总通过", "否")),
            "空间步": float(out.get("空间步") or 0),
            "时间步": float(out.get("时间步") or 0),
            "稳定比": float(out.get("稳定比") or 0),
            "稳定比通过": yes(out.get("稳定比通过", "否")),
            "初能量": float(out.get("初能量") or 0),
            "末能量": float(out.get("末能量") or 0),
            "能量漂移": float(out.get("能量漂移") or 0),
            "能量通过": yes(out.get("能量通过", "否")),
            "最大对照误差": float(out.get("最大对照误差") or 0),
            "二范对照误差": float(out.get("二范对照误差") or 0),
            "对照通过": yes(out.get("对照通过", "否")),
            "耗时毫秒": float(out.get("耗时毫秒") or 0),
            "内核耗时毫秒": float(out.get("内核耗时毫秒") or out.get("耗时毫秒") or 0),
            "耗时通过": yes(out.get("耗时通过", "否")),
            "净化编译": yes(out.get("净化编译", "否")),
            "越界写": yes(out.get("越界写", "否")),
            "格点数": int(float(out.get("格点数") or 0)),
            "摘要": out.get("摘要", ""),
            "位移抽样": samples,
            "原始退出码": None,
        }

    def _run_bin(self, asan: bool, case_id: str, time_limit_ms: float) -> dict[str, Any]:
        self.ensure_builds()
        bin_path = self._bin_asan if asan else self._bin_normal
        assert bin_path is not None
        env = os.environ.copy()
        if asan:
            env["ASAN_OPTIONS"] = "halt_on_error=1:abort_on_error=1:detect_leaks=0"
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [
                    str(bin_path),
                    "--case",
                    case_id,
                    "--format",
                    "kv",
                    "--time-limit-ms",
                    str(time_limit_ms),
                ],
                capture_output=True,
                text=True,
                env=env,
                timeout=max(5.0, time_limit_ms / 1000.0 + 5.0),
            )
        except subprocess.TimeoutExpired:
            self.stats.process_faults += 1
            raw = {
                "工况编号": case_id,
                "工况标题": case_id,
                "总通过": False,
                "摘要": "求解超时",
                "耗时毫秒": (time.perf_counter() - t0) * 1000,
                "内核耗时毫秒": 0.0,
                "稳定比通过": False,
                "能量通过": False,
                "对照通过": False,
                "耗时通过": False,
                "安检净": (False if asan else None),
                "越界写": False,
                "进程异常": True,
                "位移抽样": [],
            }
            fn = adjudicate.reconcile_asan if asan else adjudicate.reconcile_solve
            return fn(raw, raw["耗时毫秒"], time_limit_ms, case_id)
        except OSError:
            self.stats.process_faults += 1
            raw = {
                "工况编号": case_id,
                "工况标题": case_id,
                "总通过": False,
                "摘要": "进程未能启动",
                "耗时毫秒": (time.perf_counter() - t0) * 1000,
                "内核耗时毫秒": 0.0,
                "稳定比通过": False,
                "能量通过": False,
                "对照通过": False,
                "耗时通过": False,
                "安检净": (False if asan else None),
                "越界写": False,
                "进程异常": True,
                "位移抽样": [],
            }
            fn = adjudicate.reconcile_asan if asan else adjudicate.reconcile_solve
            return fn(raw, raw["耗时毫秒"], time_limit_ms, case_id)

        # 台架墙钟：耗时门的唯一裁决源。
        wall_ms = (time.perf_counter() - t0) * 1000
        text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        asan_hit = bool(
            re.search(r"ERROR: AddressSanitizer|AddressSanitizer:", text)
            or proc.returncode in (66, 1)
            and asan
            and "AddressSanitizer" in text
        )
        if asan and ("AddressSanitizer" in text or proc.returncode < 0):
            asan_hit = True

        parsed = self._parse_kv(proc.stdout or "")
        parsed["原始退出码"] = proc.returncode
        parsed["进程异常"] = proc.returncode < 0
        if parsed["进程异常"]:
            self.stats.process_faults += 1

        if asan:
            clean = (not asan_hit) and proc.returncode >= 0 and "AddressSanitizer" not in text
            if "越界写=是" in (proc.stdout or ""):
                if asan_hit or proc.returncode != 0:
                    clean = False
            parsed["安检净"] = clean
            parsed["安检说明"] = "内存安检未报非法访问" if clean else "内存安检发现异常或进程非正常结束"
        else:
            parsed["安检净"] = None
            parsed["安检说明"] = "本次为普通编译，未跑净化安检"

        title = parsed.get("工况标题") or case_id
        raw_ms = float(parsed.get("耗时毫秒") or wall_ms)
        fn = adjudicate.reconcile_asan if asan else adjudicate.reconcile_solve
        return fn(parsed, wall_ms, time_limit_ms, title)

    def solve(self, case_id: str, time_limit_ms: float) -> dict[str, Any]:
        r = self._run_bin(False, case_id, time_limit_ms)
        self.stats.solve_count += 1
        self.stats.last_solve_ms = float(r.get("耗时毫秒") or 0)
        self.stats.last_solve_verdict = bool(r.get("耗时通过"))
        self._last_solve = r
        return r

    def asan_run(self, case_id: str, time_limit_ms: float) -> dict[str, Any]:
        r = self._run_bin(True, case_id, time_limit_ms)
        self.stats.asan_count += 1
        self.stats.last_asan_ms = float(r.get("耗时毫秒") or 0)
        self.stats.last_asan_verdict = bool(r.get("耗时通过"))
        self._last_asan = r
        return r

    # —— 轮次装配：一次动作一个自包含快照 ——
    def _snapshot_counts(self) -> dict[str, int]:
        return {
            "求解次数": self.stats.solve_count,
            "安检次数": self.stats.asan_count,
            "演练次数": self.stats.drill_count,
        }

    def run_round(
        self,
        kind: str,
        case_id: str,
        solve_limit_ms: float,
        with_asan: bool = False,
        asan_limit_ms: float = 30000.0,
        drill: dict[str, Any] | None = None,
        checks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        before = self.stats.process_faults
        solve_r = self.solve(case_id, solve_limit_ms)
        asan_r = self.asan_run(case_id, asan_limit_ms) if with_asan else None
        round_faults = self.stats.process_faults - before
        return self.finalize_round(
            kind, case_id, solve_r, asan_r, round_faults, drill=drill, checks=checks
        )

    def finalize_round(
        self,
        kind: str,
        case_id: str,
        solve_r: dict[str, Any],
        asan_r: dict[str, Any] | None,
        round_faults: int,
        drill: dict[str, Any] | None = None,
        checks: list[dict[str, Any]] | None = None,
        passed: bool | None = None,
    ) -> dict[str, Any]:
        # 先定整轮耗时裁决，再把结论写回两侧摘要，保证灯与摘要同轮一致。
        tv = adjudicate.round_time_verdict(solve_r, asan_r)
        adjudicate.apply_round_time_verdict(solve_r, asan_r, tv)

        gates = adjudicate.build_gates(solve_r, asan_r, round_faults)
        chains = adjudicate.build_chains(solve_r, asan_r)
        verdict = adjudicate.round_verdict(solve_r, asan_r, round_faults)
        tier = adjudicate.classify(solve_r, asan_r, round_faults)

        round_no = len(self.rounds) + 1
        round_obj: dict[str, Any] = {
            "轮次": round_no,
            "工况": case_id,
            "工况标题": solve_r.get("工况标题") or case_id,
            "种类": kind,
            "求解": solve_r,
            "安检": asan_r,
            "轮内进程异常": round_faults,
            "整包通过": verdict,
            "门闩": gates,
            "核验链": chains,
            "凭证类别": tier,
            "演练": drill,
            "核对": checks or [],
            "班次": self._snapshot_counts(),
        }
        if passed is not None:
            round_obj["演练通过"] = passed

        # 红态凭证持久保留，不被后续绿态运行冲刷。
        if tier == "红态":
            self.last_red_round = {
                "轮次": round_no,
                "工况": case_id,
                "工况标题": round_obj["工况标题"],
                "种类": kind,
                "求解摘要": solve_r.get("摘要"),
                "求解耗时毫秒": solve_r.get("耗时毫秒"),
                "求解上限毫秒": solve_r.get("耗时上限毫秒"),
                "安检摘要": (asan_r or {}).get("摘要") if asan_r else None,
                "生成时刻": adjudicate._now_iso(),
            }

        # 落盘凭证档案 + 细网格/短促拨弦逐轮实测记录。
        record = adjudicate.evidence_record(round_obj)
        try:
            adjudicate.write_evidence(self.data, record)
            adjudicate.write_case_record(self.data, round_obj)
        except OSError:
            pass

        round_obj["最近红态"] = self.last_red_round
        self.rounds.append(round_obj)
        self.last_round = round_obj
        return round_obj

    def evidence_index(self) -> dict[str, Any]:
        return adjudicate.list_evidence(self.data)
