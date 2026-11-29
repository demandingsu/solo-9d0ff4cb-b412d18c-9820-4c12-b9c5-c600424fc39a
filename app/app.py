"""暗房放大补照单 Flask 应用。

功能：
- 配置至多 4x4 格相纸，每格目标 0..12 秒；
- 定义至多 8 块遮片各自露出的格子；
- 调用 solver 给出照光次数最少、各格恰好达标的补照单；
- 登记操作者实际使用的遮片与整秒数，据此重算补照单；
- 照光计时器：选一块遮片开灯计时、遮光暂停，一次只计一轮；
  按服务端时间累计开灯时长（暂停不计），刷新或重启后接着算；
  本轮未结束时锁住相纸行列与遮片配置，放弃本轮即解锁；
  暂停后确认入账，总时长四舍五入到整秒（舍入为 0 则保留本轮），
  入账与本轮结束一起生效，写入失败保留本轮供重试，
  同一轮反复确认只记一笔，旧轮次的确认不影响当前计时与账本；
- 无解时撤下旧单并提示，实照记录始终保留；
- 已超过目标的格子醒目标出。
状态以 JSON 持久化，默认写到环境变量 STATE_FILE 指定的文件。
"""

import json
import os
import threading
import time
from pathlib import Path

from flask import (
    Flask,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

try:  # 兼容 `python app/app.py` 与 `flask --app app.app` 两种启动方式。
    from solver import MAX_GRID, MAX_MASK, MAX_TARGET, solve
except ModuleNotFoundError:  # pragma: no cover - 仅包式启动时走此分支
    from app.solver import MAX_GRID, MAX_MASK, MAX_TARGET, solve

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = Path(
    os.environ.get("STATE_FILE", str(BASE_DIR.parent / "data" / "state.json"))
)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "darkroom-dev-secret")
_lock = threading.Lock()

CELL_LETTERS = "ABCDEFGHIJKLMNOP"


def cell_ids(rows, cols):
    return [
        f"{CELL_LETTERS[r]}{c + 1}"
        for r in range(rows)
        for c in range(cols)
    ]


def default_state():
    rows, cols = 4, 4
    return {
        "rows": rows,
        "cols": cols,
        "targets": [0] * (rows * cols),
        "masks": [[] for _ in range(MAX_MASK)],
        "logs": [],
        "next_log_id": 1,
        # 进行中的照光轮次（无则 None），结构见 _clean_round。
        "round": None,
        "next_round_id": 1,
    }


def _clean_round(raw):
    """校验持久化的轮次 dict；任何字段异常都视为当前无轮次。

    轮次结构：
        id:             轮次编号（从 1 递增，用于拒绝旧轮次的过期操作）
        mask:           0 基遮片索引
        accumulated_ms: 已结算的开灯毫秒数（各暂停分段之和）
        started_at_ms:  当前开灯分段的服务器起始毫秒；暂停时为 None
        status:         "running"（开灯计时中）或 "paused"（已遮光暂停）
    """
    if not isinstance(raw, dict):
        return None
    rid = raw.get("id")
    mask = raw.get("mask")
    acc = raw.get("accumulated_ms")
    started = raw.get("started_at_ms")
    status = raw.get("status")
    if not isinstance(rid, int) or rid < 1:
        return None
    if not isinstance(mask, int) or not (0 <= mask < MAX_MASK):
        return None
    if not isinstance(acc, int) or acc < 0:
        return None
    if status == "running":
        if not isinstance(started, int):
            return None
    elif status == "paused":
        started = None  # 暂停时没有进行中的分段
    else:
        return None
    return {
        "id": rid,
        "mask": mask,
        "accumulated_ms": acc,
        "started_at_ms": started,
        "status": status,
    }


def load_state():
    if not STATE_FILE.exists():
        return default_state()
    try:
        with STATE_FILE.open("r", encoding="utf-8") as fh:
            state = json.load(fh)
    except (json.JSONDecodeError, OSError):
        return default_state()
    # 兜底校验，防止手工改坏状态文件。
    base = default_state()
    if not isinstance(state, dict):
        return base
    rows = state.get("rows")
    cols = state.get("cols")
    if not isinstance(rows, int) or not isinstance(cols, int):
        return base
    if not (1 <= rows <= MAX_GRID and 1 <= cols <= MAX_GRID):
        return base
    n = rows * cols
    targets = state.get("targets")
    if not isinstance(targets, list) or len(targets) != n:
        return base
    try:
        targets = [int(t) for t in targets]
    except (TypeError, ValueError):
        return base
    if any(not (0 <= t <= MAX_TARGET) for t in targets):
        return base
    masks = state.get("masks")
    if not isinstance(masks, list) or len(masks) != MAX_MASK:
        return base
    valid = set(cell_ids(rows, cols))
    clean_masks = []
    for cover in masks:
        if not isinstance(cover, list):
            return base
        clean_masks.append([c for c in cover if c in valid])
    logs = state.get("logs")
    if not isinstance(logs, list):
        return base
    clean_logs = []
    for entry in logs:
        if not isinstance(entry, dict):
            return base
        m, s = entry.get("mask"), entry.get("seconds")
        if not isinstance(m, int) or not isinstance(s, int):
            return base
        if 0 <= m < MAX_MASK and s >= 1:
            clean_logs.append({"id": int(entry["id"]), "mask": m, "seconds": s})
    next_id = state.get("next_log_id")
    if not isinstance(next_id, int) or next_id < 1:
        next_id = (max((e["id"] for e in clean_logs), default=0) + 1)
    rnd = _clean_round(state.get("round"))
    next_round_id = state.get("next_round_id")
    if not isinstance(next_round_id, int) or next_round_id < 1:
        next_round_id = (rnd["id"] + 1) if rnd else 1
    return {
        "rows": rows,
        "cols": cols,
        "targets": targets,
        "masks": clean_masks,
        "logs": clean_logs,
        "next_log_id": next_id,
        "round": rnd,
        "next_round_id": next_round_id,
    }


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_FILE)


# ---------- 照光计时器辅助 ----------


def _now_ms():
    """服务端当前时间（毫秒）。单独成函数，便于测试替换时钟。"""
    return int(time.time() * 1000)


def _try_save(state):
    """持久化失败（如磁盘写不进）时返回 False，由调用方提示重试。"""
    try:
        save_state(state)
    except OSError:
        return False
    return True


def round_elapsed_ms(rnd, now_ms):
    """本轮累计开灯毫秒 = 已结算的暂停分段 + 进行中的分段（按服务端时间）。"""
    total = rnd["accumulated_ms"]
    if rnd["status"] == "running" and rnd["started_at_ms"] is not None:
        total += max(0, now_ms - rnd["started_at_ms"])
    return total


def round_public_info(state, now_ms):
    """模板与 /round/status 共用的轮次视图；无轮次时返回 None。"""
    rnd = state.get("round")
    if rnd is None:
        return None
    elapsed = round_elapsed_ms(rnd, now_ms)
    return {
        "id": rnd["id"],
        "mask": rnd["mask"],
        "status": rnd["status"],
        "elapsed_ms": elapsed,
        "rounded_seconds": (elapsed + 500) // 1000,  # 四舍五入到整秒
        "accumulated_ms": rnd["accumulated_ms"],
        "started_at_ms": rnd["started_at_ms"],
    }


def _posted_round_id():
    """表单携带的轮次编号；缺失或非法时返回 None（必然与当前轮次不符）。"""
    try:
        return int(request.form.get("round_id", ""))
    except (TypeError, ValueError):
        return None


def build_view(state):
    ids = cell_ids(state["rows"], state["cols"])
    index_of = {cid: i for i, cid in enumerate(ids)}
    masks_idx = [
        [index_of[cid] for cid in cover if cid in index_of]
        for cover in state["masks"]
    ]
    applied = [(entry["mask"], entry["seconds"]) for entry in state["logs"]]
    result = solve(state["targets"], masks_idx, applied)

    received = [0] * len(ids)
    for mask_idx, seconds in applied:
        for cell in masks_idx[mask_idx]:
            received[cell] += seconds

    cells = []
    for i, cid in enumerate(ids):
        cells.append(
            {
                "id": cid,
                "target": state["targets"][i],
                "received": received[i],
                "remaining": result["remaining"][i],
                "over": result["remaining"][i] < 0,
            }
        )

    mask_sets = [set(cover) for cover in state["masks"]]
    return {
        "ids": ids,
        "cells": cells,
        "mask_sets": mask_sets,
        "result": result,
        "max_mask": MAX_MASK,
        "max_target": MAX_TARGET,
        "max_grid": MAX_GRID,
    }


@app.route("/", methods=["GET"])
def index():
    with _lock:
        state = load_state()
        view = build_view(state)
        now = _now_ms()
        round_info = round_public_info(state, now)
    return render_template(
        "index.html",
        state=state,
        round_info=round_info,
        server_now_ms=now,
        **view,
    )


@app.route("/config", methods=["POST"])
def update_config():
    with _lock:
        state = load_state()
        try:
            rows = int(request.form.get("rows", ""))
            cols = int(request.form.get("cols", ""))
        except (TypeError, ValueError):
            flash("行列数必须是整数。", "error")
            return redirect(url_for("index"))
        if not (1 <= rows <= MAX_GRID and 1 <= cols <= MAX_GRID):
            flash(f"行列数均须在 1 到 {MAX_GRID} 之间。", "error")
            return redirect(url_for("index"))

        n = rows * cols
        targets = []
        for i in range(n):
            raw = request.form.get(f"target_{i}", "").strip()
            if raw == "":
                targets.append(0)
                continue
            try:
                value = int(raw)
            except ValueError:
                flash(f"格子目标秒数必须是整数（第 {i + 1} 格收到 {raw!r}）。", "error")
                return redirect(url_for("index"))
            if not (0 <= value <= MAX_TARGET):
                flash(f"格子目标秒数须在 0 到 {MAX_TARGET} 之间。", "error")
                return redirect(url_for("index"))
            targets.append(value)

        valid = set(cell_ids(rows, cols))
        masks = []
        for j in range(MAX_MASK):
            cover = request.form.getlist(f"mask_{j}")
            bad = [c for c in cover if c not in valid]
            if bad:
                flash(f"遮片 {j + 1} 含无效格子：{', '.join(bad)}。", "error")
                return redirect(url_for("index"))
            masks.append(cover)

        # 本轮照光未结束时，相纸行列与遮片配置锁定（目标秒数仍可调整）。
        if state.get("round") is not None and (
            rows != state["rows"]
            or cols != state["cols"]
            or masks != state["masks"]
        ):
            flash(
                "本轮照光未结束：相纸行列与遮片配置已锁定，"
                "请先确认入账或放弃本轮。",
                "error",
            )
            return redirect(url_for("index"))

        state["rows"] = rows
        state["cols"] = cols
        state["targets"] = targets
        state["masks"] = masks
        save_state(state)
        view = build_view(state)
        result = view["result"]
        if result["feasible"]:
            if result["steps"]:
                flash(
                    f"设置已更新，补照单已重算：还需照 {len(result['steps'])} 次。",
                    "success",
                )
            else:
                flash("设置已更新：各格已达标，无需补照。", "success")
        else:
            flash("设置已更新，但当前状况无解，旧补照单已撤下。", "error")
    return redirect(url_for("index"))


@app.route("/logs", methods=["POST"])
def add_log():
    with _lock:
        state = load_state()
        try:
            mask_idx = int(request.form.get("mask", ""))
            seconds = int(request.form.get("seconds", ""))
        except (TypeError, ValueError):
            flash("遮片编号和秒数必须是整数。", "error")
            return redirect(url_for("index"))
        if not (1 <= mask_idx <= MAX_MASK):
            flash(f"遮片编号须在 1 到 {MAX_MASK} 之间。", "error")
            return redirect(url_for("index"))
        mask_idx -= 1  # 表单为 1 基编号，内部按 0 基索引存储。
        if seconds < 1:
            flash("每次照光须为正整数秒。", "error")
            return redirect(url_for("index"))

        entry = {
            "id": state["next_log_id"],
            "mask": mask_idx,
            "seconds": seconds,
        }
        state["logs"].append(entry)
        state["next_log_id"] += 1
        save_state(state)
        view = build_view(state)
        result = view["result"]
        if result["feasible"]:
            if result["steps"]:
                flash(
                    f"已登记：遮片 {mask_idx + 1} 照 {seconds} 秒；"
                    f"更新后的补照单还需 {len(result['steps'])} 次。",
                    "success",
                )
            else:
                flash(
                    f"已登记：遮片 {mask_idx + 1} 照 {seconds} 秒；各格恰好达标。",
                    "success",
                )
        else:
            flash(
                f"已登记：遮片 {mask_idx + 1} 照 {seconds} 秒。"
                "此后无法恰好达标，已撤下旧补照单，实照记录保留。",
                "error",
            )
    return redirect(url_for("index"))


@app.route("/logs/<int:log_id>/delete", methods=["POST"])
def delete_log(log_id):
    with _lock:
        state = load_state()
        before = len(state["logs"])
        state["logs"] = [e for e in state["logs"] if e["id"] != log_id]
        if len(state["logs"]) == before:
            flash(f"未找到编号为 {log_id} 的实照记录。", "error")
        else:
            save_state(state)
            view = build_view(state)
            result = view["result"]
            if result["feasible"]:
                flash(f"已撤销记录 #{log_id}，补照单已重算。", "success")
            else:
                flash(f"已撤销记录 #{log_id}，但当前状况仍然无解。", "error")
    return redirect(url_for("index"))


@app.route("/logs/reset", methods=["POST"])
def reset_logs():
    with _lock:
        state = load_state()
        state["logs"] = []
        state["next_log_id"] = 1
        save_state(state)
        flash("实照记录已清空，补照单按目标重新生成。", "success")
    return redirect(url_for("index"))


# ---------- 照光计时器路由 ----------


@app.route("/round/start", methods=["POST"])
def start_round():
    """开灯开始新一轮：一次只计一轮，开始即进入计时状态。"""
    with _lock:
        state = load_state()
        if state.get("round") is not None:
            flash("已有一轮照光未结束，一次只计一轮。", "error")
            return redirect(url_for("index"))
        try:
            mask_idx = int(request.form.get("mask", ""))
        except (TypeError, ValueError):
            flash("遮片编号必须是整数。", "error")
            return redirect(url_for("index"))
        if not (1 <= mask_idx <= MAX_MASK):
            flash(f"遮片编号须在 1 到 {MAX_MASK} 之间。", "error")
            return redirect(url_for("index"))
        mask_idx -= 1  # 表单为 1 基编号，内部按 0 基索引存储。
        if not state["masks"][mask_idx]:
            flash(f"遮片 {mask_idx + 1} 未定义露出格子，无法开始计时。", "error")
            return redirect(url_for("index"))
        rnd = {
            "id": state["next_round_id"],
            "mask": mask_idx,
            "accumulated_ms": 0,
            "started_at_ms": _now_ms(),
            "status": "running",
        }
        state["round"] = rnd
        state["next_round_id"] += 1
        if _try_save(state):
            flash(
                f"第 {rnd['id']} 轮照光开始：遮片 {mask_idx + 1}，开灯计时中。"
                "相纸行列与遮片配置已锁定。",
                "success",
            )
        else:
            flash("状态写入失败，本轮未能开始，请重试。", "error")
    return redirect(url_for("index"))


@app.route("/round/pause", methods=["POST"])
def pause_round():
    """遮光暂停：结算当前开灯分段，暂停的时间不计。"""
    with _lock:
        state = load_state()
        rnd = state.get("round")
        if rnd is None:
            flash("当前没有进行中的轮次。", "error")
            return redirect(url_for("index"))
        if _posted_round_id() != rnd["id"]:
            flash("该轮次已结束，此操作不影响当前计时。", "error")
            return redirect(url_for("index"))
        if rnd["status"] != "running":
            flash("本轮已处于遮光暂停状态。", "error")
            return redirect(url_for("index"))
        now = _now_ms()
        rnd["accumulated_ms"] += max(0, now - rnd["started_at_ms"])
        rnd["started_at_ms"] = None
        rnd["status"] = "paused"
        if _try_save(state):
            flash(
                f"第 {rnd['id']} 轮已遮光暂停，累计开灯 "
                f"{rnd['accumulated_ms'] / 1000:.1f} 秒。",
                "success",
            )
        else:
            flash("状态写入失败，暂停未生效，请重试。", "error")
    return redirect(url_for("index"))


@app.route("/round/resume", methods=["POST"])
def resume_round():
    """开灯续照：从暂停处继续累计。"""
    with _lock:
        state = load_state()
        rnd = state.get("round")
        if rnd is None:
            flash("当前没有进行中的轮次。", "error")
            return redirect(url_for("index"))
        if _posted_round_id() != rnd["id"]:
            flash("该轮次已结束，此操作不影响当前计时。", "error")
            return redirect(url_for("index"))
        if rnd["status"] != "paused":
            flash("本轮正在计时，无需续照。", "error")
            return redirect(url_for("index"))
        rnd["started_at_ms"] = _now_ms()
        rnd["status"] = "running"
        if _try_save(state):
            flash(f"第 {rnd['id']} 轮开灯续照，继续计时。", "success")
        else:
            flash("状态写入失败，续照未生效，请重试。", "error")
    return redirect(url_for("index"))


@app.route("/round/confirm", methods=["POST"])
def confirm_round():
    """确认入账：把本轮总时长四舍五入到整秒记入实照，并结束本轮。

    入账与本轮结束写在同一次持久化里，一起生效；写入失败则本轮
    原样保留供重试。同一轮反复确认只记一笔（确认后轮次即不存在），
    旧轮次的确认因编号不符被拒绝，不影响当前计时与账本。
    """
    with _lock:
        state = load_state()
        rnd = state.get("round")
        if rnd is None:
            flash("没有待确认的轮次：本轮可能已入账或已放弃。", "error")
            return redirect(url_for("index"))
        if _posted_round_id() != rnd["id"]:
            flash("旧轮次的确认无效，当前计时与账本不受影响。", "error")
            return redirect(url_for("index"))
        if rnd["status"] != "paused":
            flash("请先遮光暂停，再确认入账。", "error")
            return redirect(url_for("index"))
        elapsed_ms = round_elapsed_ms(rnd, _now_ms())
        seconds = (elapsed_ms + 500) // 1000  # 四舍五入到整秒
        if seconds < 1:
            flash(
                f"累计开灯 {elapsed_ms / 1000:.1f} 秒，四舍五入为 0 秒："
                "本轮保留，可继续照光后再确认。",
                "error",
            )
            return redirect(url_for("index"))
        entry = {
            "id": state["next_log_id"],
            "mask": rnd["mask"],
            "seconds": seconds,
        }
        state["logs"].append(entry)
        state["next_log_id"] += 1
        state["round"] = None  # 实照入账与本轮结束一起生效
        if not _try_save(state):
            # 磁盘上的状态未被改动：本轮仍在，可重试确认。
            flash("入账写入失败，本轮保留，请重试确认。", "error")
            return redirect(url_for("index"))
        view = build_view(state)
        result = view["result"]
        prefix = f"第 {rnd['id']} 轮已入账：遮片 {rnd['mask'] + 1} 照 {seconds} 秒"
        if result["feasible"]:
            if result["steps"]:
                flash(
                    f"{prefix}；补照单已更新，还需照 {len(result['steps'])} 次。",
                    "success",
                )
            else:
                flash(f"{prefix}；各格恰好达标。", "success")
        else:
            flash(
                f"{prefix}。此后无法恰好达标，已撤下旧补照单，实照记录保留。",
                "error",
            )
    return redirect(url_for("index"))


@app.route("/round/abandon", methods=["POST"])
def abandon_round():
    """放弃本轮：累计时长不入账，同时解除配置锁定。"""
    with _lock:
        state = load_state()
        rnd = state.get("round")
        if rnd is None:
            flash("当前没有进行中的轮次。", "error")
            return redirect(url_for("index"))
        if _posted_round_id() != rnd["id"]:
            flash("该轮次已结束，此操作不影响当前计时。", "error")
            return redirect(url_for("index"))
        state["round"] = None
        if _try_save(state):
            flash(
                f"第 {rnd['id']} 轮已放弃，未入账；相纸行列与遮片配置已解锁。",
                "success",
            )
        else:
            flash("状态写入失败，放弃未生效，请重试。", "error")
    return redirect(url_for("index"))


@app.route("/round/status")
def round_status():
    """计时器状态（JSON），供页面脚本对账与跨标签页同步。"""
    with _lock:
        state = load_state()
        now = _now_ms()
        info = round_public_info(state, now)
    return jsonify({"round": info, "server_now_ms": now})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
