# -*- coding: utf-8 -*-
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .catalog import CASES, DRILLS
from .workspace import WaveWorkspace

ROOT = Path(
    os.environ.get("弦笼目录")
    or os.environ.get("WAVECAGE_ROOT")
    or str(Path(__file__).resolve().parents[2])
)
SOLVE_MS_LIMIT = float(os.environ.get("求解耗时上限毫秒") or 15000)
ASAN_MS_LIMIT = float(os.environ.get("安检耗时上限毫秒") or 30000)

app = FastAPI(title="弦笼")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

ws = WaveWorkspace(ROOT)

CASE_IDS = {c["编号"] for c in CASES}


class CaseBody(BaseModel):
    编号: str = Field(min_length=1)


class DrillBody(BaseModel):
    编号: str = Field(min_length=1)


def _round_public(round_obj: dict[str, Any]) -> dict[str, Any]:
    """对外的轮次快照：兼容旧的「结果/门闩/班次」键。"""
    out = dict(round_obj)
    out.setdefault("结果", round_obj.get("求解"))
    return out


@app.on_event("startup")
def _startup() -> None:
    ws.ensure_builds()


@app.get("/api/health")
def health():
    return {"状态": "正常", "服务": "弦笼"}


@app.get("/api/status")
def status():
    tools = ws.tool_status()
    return {
        "求解次数": ws.stats.solve_count,
        "安检次数": ws.stats.asan_count,
        "演练次数": ws.stats.drill_count,
        "进程异常": ws.stats.process_faults,
        "最近求解毫秒": round(ws.stats.last_solve_ms, 3),
        "最近安检毫秒": round(ws.stats.last_asan_ms, 3),
        "求解耗时上限毫秒": SOLVE_MS_LIMIT,
        "安检耗时上限毫秒": ASAN_MS_LIMIT,
        "最近求解裁决": ("合规" if ws.stats.last_solve_verdict else "超限") if ws.stats.last_solve_verdict is not None else "未跑",
        "最近安检裁决": ("合规" if ws.stats.last_asan_verdict else "超限") if ws.stats.last_asan_verdict is not None else "未跑",
        "工况数": len(CASES),
        "编译器就绪": tools["编译器"],
        "构建器就绪": tools["构建器"],
        "普通二进制就绪": tools["普通二进制"],
        "净化二进制就绪": tools["净化二进制"],
        "说明": "弦笼实验台运行中。左侧弦册选工况，中间弦床看轮廓，右侧闸列看裁决，底栏跑演练与摘要。",
    }


@app.get("/api/catalog")
def catalog():
    return {"工况": CASES, "演练": DRILLS}


@app.post("/api/solve")
def solve(body: CaseBody):
    if body.编号 not in CASE_IDS:
        raise HTTPException(400, "未知工况")
    r = ws.run_round("求解", body.编号, SOLVE_MS_LIMIT, with_asan=False)
    return _round_public(r)


@app.post("/api/asan")
def asan(body: CaseBody):
    if body.编号 not in CASE_IDS:
        raise HTTPException(400, "未知工况")
    # 安检侧核验链首步为「推进求解」，故本轮先跑一次普通求解再跑净化安检。
    r = ws.run_round("安检", body.编号, SOLVE_MS_LIMIT, with_asan=True, asan_limit_ms=ASAN_MS_LIMIT)
    return _round_public(r)


@app.post("/api/drill")
def drill(body: DrillBody):
    d = next((x for x in DRILLS if x["编号"] == body.编号), None)
    if not d:
        raise HTTPException(400, "未知演练")
    case_id = d["工况"]
    with_asan = bool(d.get("要安检"))
    before = ws.stats.process_faults
    solve_r = ws.solve(case_id, SOLVE_MS_LIMIT)
    asan_r = ws.asan_run(case_id, ASAN_MS_LIMIT) if with_asan else None
    ws.stats.drill_count += 1
    round_faults = ws.stats.process_faults - before

    checks: list[dict[str, Any]] = []
    if "期望总通过" in d:
        checks.append({"项": "总通过", "通过": bool(solve_r.get("总通过")) == bool(d["期望总通过"])})
    if d.get("期望稳定比红"):
        checks.append({"项": "稳定比红", "通过": not bool(solve_r.get("稳定比通过"))})
    if "期望安检净" in d and asan_r is not None:
        checks.append({"项": "安检净", "通过": bool(asan_r.get("安检净")) == bool(d["期望安检净"])})
    # 耗时门：求解与如跑的安检都须在本轮耗时合规，不得以其他门亮绿冒充。
    time_ok = bool(solve_r.get("耗时通过")) and (asan_r is None or bool(asan_r.get("耗时通过")))
    checks.append({"项": "耗时门", "通过": time_ok})

    passed = all(c["通过"] for c in checks) if checks else bool(solve_r.get("总通过"))

    # 把已跑出的结果装入轮次（不再重复求解/安检）。
    return ws.finalize_round(
        "演练", case_id, solve_r, asan_r, round_faults, drill=d, checks=checks, passed=passed
    )


@app.get("/api/last")
def last():
    return {
        "轮次": ws.last_round,
        "最近求解": ws._last_solve,
        "最近安检": ws._last_asan,
        "最近红态": ws.last_red_round,
        "门闩": (ws.last_round or {}).get("门闩"),
        "核验链": (ws.last_round or {}).get("核验链"),
    }


@app.get("/api/evidence")
def evidence():
    return ws.evidence_index()


@app.get("/api/export")
def export():
    r = ws.last_round or {}
    s = r.get("求解") or {}
    a = r.get("安检") or {}

    def _ms_block(run: dict[str, Any] | None, label: str) -> list[str]:
        if not run:
            return [f"{label}：未跑"]
        return [
            f"{label}：实测 {float(run.get('耗时毫秒') or 0):.3f} ms / 上限 {float(run.get('耗时上限毫秒') or 0):.3f} ms"
            f"（{'合规' if run.get('耗时通过') else '超限'}）"
        ]

    lines = [
        "弦况摘要",
        f"轮次：{r.get('轮次', '—')}（{r.get('种类', '—')}）",
        f"工况：{s.get('工况标题') or '（尚未求解）'}",
        f"整包通过：{'是' if r.get('整包通过') else '否'}",
        f"稳定比：{s.get('稳定比')}（{'过' if s.get('稳定比通过') else '红'}）",
        f"能量漂移：{s.get('能量漂移')}（{'过' if s.get('能量通过') else '红'}）",
        f"最大对照误差：{s.get('最大对照误差')}（{'过' if s.get('对照通过') else '红'}）",
        *_ms_block(s or None, "求解耗时"),
        *_ms_block(a or None, "安检耗时"),
        f"安检：{a.get('安检说明') or '未跑'}",
        f"摘要：{s.get('摘要') or ''}",
        f"凭证类别：{r.get('凭证类别', '—')}",
        f"求解次数：{ws.stats.solve_count}；安检次数：{ws.stats.asan_count}；演练次数：{ws.stats.drill_count}",
    ]
    return {"文本": "\n".join(lines), "行": lines}
