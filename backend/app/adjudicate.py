# -*- coding: utf-8 -*-
"""同轮耗时裁决与凭证档案（纯函数，便于单测）。

设计要点：
- 耗时门的唯一裁决源是「台架墙钟」实测毫秒（后端 time.perf_counter 测得），
  C++ 内核自报的耗时只作为留档，不参与最终裁决。
- 所有门闩、核验链、整包结论、凭证档案都由同一轮次数据派生，杜绝跨轮借状态。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

# 需要沉淀逐轮实测记录的工况（细网格弦 / 短促拨弦）。
RECORD_CASES = ("fine_mesh", "short_burst")


def _now_iso() -> str:
    now = time.time()
    base = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now))
    return f"{base}.{int(now * 1e6) % 1_000_000:06d}Z"


def _fmt_ms(v: Any) -> str:
    try:
        return f"{float(v):.3f}"
    except (TypeError, ValueError):
        return "—"


def _summary_prefix(title: str, ok: bool) -> str:
    if ok:
        return f"工况「{title}」四门同过"
    return f"工况「{title}」未齐"


def round_time_verdict(solve: dict[str, Any] | None, asan: dict[str, Any] | None) -> bool | None:
    """整轮耗时裁决：求解与如跑的安检必须同时合规，任一超时即整轮红。

    返回 None 表示本轮没有任何耗时读数（未跑）。
    """
    if not solve:
        return None
    solve_ok = bool(solve.get("耗时通过"))
    if asan is not None and not bool(asan.get("耗时通过")):
        return False
    return solve_ok


def apply_round_time_verdict(
    solve: dict[str, Any] | None, asan: dict[str, Any] | None, verdict: bool | None
) -> None:
    """把整轮耗时裁决写回求解/安检摘要，保证灯与摘要不再相左。

    仅当整轮耗时红时：在摘要前加「整轮耗时红」标记，且总通过强制为 False。
    """
    if verdict is not False:
        return
    for run, label in ((solve, "求解"), (asan, "安检")):
        if not run:
            continue
        cur = run.get("摘要") or ""
        # 抹掉与整轮红相左的「四门同过」字样，改判「未齐」。
        if "四门同过" in cur:
            cur = cur.replace("四门同过", "整轮耗时红（未齐）", 1)
        if "整轮耗时红" not in cur:
            cur = f"整轮耗时红（{label}侧或邻侧超限）；" + cur
        run["摘要"] = cur
        run["总通过"] = False


def reconcile_solve(raw: dict[str, Any], wall_ms: float, limit_ms: float, title: str) -> dict[str, Any]:
    """以墙钟实测毫秒重算求解结论。返回原地更新后的 dict。"""
    out = dict(raw)
    out.setdefault("内核耗时毫秒", out.get("耗时毫秒"))
    out["耗时毫秒"] = round(float(wall_ms), 3)
    out["内核耗时毫秒"] = round(float(out.get("内核耗时毫秒") or 0.0), 3)
    out["耗时上限毫秒"] = float(limit_ms)
    out["判定来源"] = "台架墙钟"

    time_ok = float(out["耗时毫秒"]) <= float(limit_ms) + 1e-9
    out["耗时通过"] = time_ok

    oob = bool(out.get("越界写"))
    proc_fault = bool(out.get("进程异常"))
    ok = (
        bool(out.get("稳定比通过"))
        and bool(out.get("能量通过"))
        and bool(out.get("对照通过"))
        and time_ok
        and not oob
        and not proc_fault
    )
    out["总通过"] = ok

    reasons = []
    if not out.get("稳定比通过"):
        reasons.append("稳定比红")
    if not out.get("能量通过"):
        reasons.append("能量红")
    if not out.get("对照通过"):
        reasons.append("对照红")
    if not time_ok:
        reasons.append("耗时红")
    if oob:
        reasons.append("触发越界写")
    if proc_fault:
        reasons.append("进程异常")

    # 显式写出实测/上限，供细网格弦与短促拨弦逐轮对账。
    timing = f"实测 {_fmt_ms(out['耗时毫秒'])} ms / 上限 {_fmt_ms(limit_ms)} ms（{'合规' if time_ok else '超限'}）"
    if ok:
        summary = f"{_summary_prefix(title, True)}；{timing}"
    else:
        summary = f"{_summary_prefix(title, False)}；{'；'.join(reasons)}；{timing}"
    out["摘要"] = summary
    return out


def reconcile_asan(raw: dict[str, Any], wall_ms: float, limit_ms: float, title: str) -> dict[str, Any]:
    """以墙钟实测毫秒重算安检结论。"""
    out = dict(raw)
    out.setdefault("内核耗时毫秒", out.get("耗时毫秒"))
    out["耗时毫秒"] = round(float(wall_ms), 3)
    out["内核耗时毫秒"] = round(float(out.get("内核耗时毫秒") or 0.0), 3)
    out["耗时上限毫秒"] = float(limit_ms)
    out["判定来源"] = "台架墙钟"

    time_ok = float(out["耗时毫秒"]) <= float(limit_ms) + 1e-9
    out["耗时通过"] = time_ok

    oob = bool(out.get("越界写"))
    proc_fault = bool(out.get("进程异常"))
    asan_clean = bool(out.get("安检净"))
    ok = (
        bool(out.get("稳定比通过"))
        and bool(out.get("能量通过"))
        and bool(out.get("对照通过"))
        and time_ok
        and asan_clean
        and not oob
        and not proc_fault
    )
    out["总通过"] = ok

    reasons = []
    if not out.get("稳定比通过"):
        reasons.append("稳定比红")
    if not out.get("能量通过"):
        reasons.append("能量红")
    if not out.get("对照通过"):
        reasons.append("对照红")
    if not asan_clean:
        reasons.append("安检红")
    if not time_ok:
        reasons.append("安检耗时红")
    if oob:
        reasons.append("触发越界写")
    if proc_fault:
        reasons.append("进程异常")

    timing = f"实测 {_fmt_ms(out['耗时毫秒'])} ms / 上限 {_fmt_ms(limit_ms)} ms（{'合规' if time_ok else '超限'}）"
    head = f"安检「{title}」" + ("净绿" if ok else "未净")
    out["摘要"] = head + (f"；{'；'.join(reasons)}" if reasons else "") + f"；{timing}"
    return out


def build_gates(solve: dict[str, Any] | None, asan: dict[str, Any] | None, round_faults: int) -> dict[str, Any]:
    """门闩完全由本轮数据派生；未跑即 None，绝不回落到历史轮次。"""
    s = solve or {}
    a = asan  # 注意：None 表示本轮未跑，不回落
    solve_ms = float(s.get("耗时毫秒") or 0)
    asan_ms = float((a or {}).get("耗时毫秒") or 0) if a else 0.0
    asan_clean = (a or {}).get("安检净")

    gates: dict[str, Any] = {
        "进程异常": {
            "通过": round_faults == 0,
            "实际": round_faults,
            "上限": 0,
            "说明": "本轮求解/安检不得异常退出",
        },
        "稳定比": {
            "通过": bool(s.get("稳定比通过")) if s else None,
            "实际": s.get("稳定比"),
            "说明": "稳定比须落在门内",
        },
        "能量漂移": {
            "通过": bool(s.get("能量通过")) if s else None,
            "实际": s.get("能量漂移"),
            "说明": "能量漂移须落在门内",
        },
        "对照误差": {
            "通过": bool(s.get("对照通过")) if s else None,
            "实际": s.get("最大对照误差"),
            "说明": "与参考解最大误差须落在门内",
        },
        "求解耗时": {
            "通过": bool(s.get("耗时通过")) if s else None,
            "实际毫秒": round(solve_ms, 3),
            "上限毫秒": s.get("耗时上限毫秒"),
            "说明": "单次求解台架实测耗时",
        },
        "内存安检": {
            "通过": (bool(asan_clean) if asan_clean is not None else None),
            "实际": "净" if asan_clean else ("未跑" if asan_clean is None else "红"),
            "说明": "净化编译下不得非法访问",
        },
        "安检耗时": {
            "通过": (bool(a.get("耗时通过")) if a else None),
            "实际毫秒": round(asan_ms, 3) if a else None,
            "上限毫秒": a.get("耗时上限毫秒") if a else None,
            "说明": "单次安检台架实测耗时",
        },
    }
    return gates


def round_verdict(solve: dict[str, Any] | None, asan: dict[str, Any] | None, round_faults: int) -> bool:
    """整包结论：任一耗时红即判败；未跑安检不阻求解侧绿灯。"""
    if round_faults != 0:
        return False
    if not solve or not bool(solve.get("总通过")):
        return False
    if asan is not None and not bool(asan.get("总通过")):
        return False
    return True


def _step(label: str, run: dict[str, Any] | None) -> dict[str, Any]:
    if run is None:
        return {
            "环节": label,
            "耗时毫秒": None,
            "上限毫秒": None,
            "裁决": "未跑",
            "通过": None,
        }
    ok = bool(run.get("耗时通过"))
    return {
        "环节": label,
        "耗时毫秒": round(float(run.get("耗时毫秒") or 0.0), 3),
        "上限毫秒": run.get("耗时上限毫秒"),
        "裁决": "合规" if ok else "超限",
        "通过": ok,
    }


def build_chains(solve: dict[str, Any] | None, asan: dict[str, Any] | None) -> dict[str, Any]:
    """两条核验链；一致 = 各已跑环节的耗时裁决全部相同（同轮唯一耗时裁决）。"""
    verdict = round_time_verdict(solve, asan)

    def _tagged(step: dict[str, Any]) -> dict[str, Any]:
        # 未跑环节不参与裁决；已跑环节统一采用整轮耗时裁决，杜绝灯与摘要相左。
        if step["通过"] is None:
            return step
        out = dict(step)
        out["通过"] = verdict
        out["裁决"] = "未跑" if verdict is None else ("合规" if verdict else "超限")
        return out

    solve_chain = [
        _tagged(_step("闸列耗时", solve)),
        _tagged(_step("摘要", solve)),
        _tagged(_step("净化安检", asan)),
        _tagged(_step("演练", solve)),
    ]
    asan_chain = [
        _tagged(_step("推进求解", solve)),
        _tagged(_step("闸列", asan)),
        _tagged(_step("摘要", asan)),
        _tagged(_step("演练", asan)),
        _tagged(_step("弦床", solve)),
    ]

    def _consistent(chain: list[dict[str, Any]]) -> bool:
        verdicts = {c["通过"] for c in chain if c["通过"] is not None}
        return len(verdicts) <= 1

    return {
        "耗时裁决": "未跑" if verdict is None else ("合规" if verdict else "超限"),
        "求解侧": {"步骤": solve_chain, "一致": _consistent(solve_chain)},
        "安检侧": {"步骤": asan_chain, "一致": _consistent(asan_chain)},
    }


def classify(solve: dict[str, Any] | None, asan: dict[str, Any] | None, round_faults: int) -> str:
    """红态/绿态。任一门红（含耗时红）即红态。"""
    if round_faults != 0:
        return "红态"
    if not solve:
        return "红态"
    if not bool(solve.get("耗时通过")):
        return "红态"
    if asan is not None and not bool(asan.get("耗时通过")):
        return "红态"
    if not round_verdict(solve, asan, round_faults):
        return "红态"
    return "绿态"


def evidence_record(round_obj: dict[str, Any]) -> dict[str, Any]:
    """构造凭证档案内容（红态/绿态通用）。"""
    s = round_obj.get("求解") or {}
    a = round_obj.get("安检") or {}
    tier = classify(s, a if a else None, int(round_obj.get("轮内进程异常") or 0))
    return {
        "档案": tier,
        "轮次": round_obj.get("轮次"),
        "生成时刻": _now_iso(),
        "工况": round_obj.get("工况"),
        "工况标题": round_obj.get("工况标题"),
        "种类": round_obj.get("种类"),
        "求解": {
            "耗时毫秒": s.get("耗时毫秒"),
            "内核耗时毫秒": s.get("内核耗时毫秒"),
            "耗时上限毫秒": s.get("耗时上限毫秒"),
            "耗时通过": s.get("耗时通过"),
            "总通过": s.get("总通过"),
            "摘要": s.get("摘要"),
        },
        "安检": (
            {
                "耗时毫秒": a.get("耗时毫秒"),
                "耗时上限毫秒": a.get("耗时上限毫秒"),
                "耗时通过": a.get("耗时通过"),
                "总通过": a.get("总通过"),
                "摘要": a.get("摘要"),
            }
            if a
            else None
        ),
        "整包通过": round_obj.get("整包通过"),
        "核验链": round_obj.get("核验链"),
    }


def write_evidence(base_dir: Path, record: dict[str, Any]) -> Path:
    """落盘到 evidence/red|green；文件名含轮次与微秒级时刻，时刻清晰可区分。"""
    tier = record.get("档案") or "红态"
    sub = "green" if tier == "绿态" else "red"
    folder = Path(base_dir) / "evidence" / sub
    folder.mkdir(parents=True, exist_ok=True)
    stamp = record.get("生成时刻", _now_iso()).replace(":", "").replace("-", "")
    name = f"{sub}-r{record.get('轮次')}-{stamp}.json"
    path = folder / name
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def write_case_record(base_dir: Path, round_obj: dict[str, Any]) -> Path | None:
    """细网格弦/短促拨弦逐轮实测记录（jsonl 追加）。"""
    case_id = round_obj.get("工况")
    if case_id not in RECORD_CASES:
        return None
    folder = Path(base_dir) / "records"
    folder.mkdir(parents=True, exist_ok=True)
    s = round_obj.get("求解") or {}
    a = round_obj.get("安检") or {}
    row = {
        "轮次": round_obj.get("轮次"),
        "生成时刻": _now_iso(),
        "工况": case_id,
        "工况标题": round_obj.get("工况标题"),
        "求解实测毫秒": s.get("耗时毫秒"),
        "求解上限毫秒": s.get("耗时上限毫秒"),
        "求解裁决": "合规" if s.get("耗时通过") else "超限",
        "安检实测毫秒": a.get("耗时毫秒"),
        "安检上限毫秒": a.get("耗时上限毫秒"),
        "安检裁决": ("合规" if a.get("耗时通过") else "超限") if a else "未跑",
        "整包通过": round_obj.get("整包通过"),
        "摘要": s.get("摘要"),
    }
    path = folder / f"{case_id}.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


def list_evidence(base_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """列出红/绿档案与生成时刻，最近在前。"""
    out: dict[str, list[dict[str, Any]]] = {"红态": [], "绿态": []}
    root = Path(base_dir) / "evidence"
    for sub, key in (("red", "红态"), ("green", "绿态")):
        folder = root / sub
        if not folder.exists():
            continue
        for p in sorted(folder.glob("*.json"), reverse=True):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            out[key].append(
                {
                    "文件": p.name,
                    "轮次": data.get("轮次"),
                    "生成时刻": data.get("生成时刻"),
                    "工况": data.get("工况"),
                    "工况标题": data.get("工况标题"),
                    "整包通过": data.get("整包通过"),
                }
            )
    return out
