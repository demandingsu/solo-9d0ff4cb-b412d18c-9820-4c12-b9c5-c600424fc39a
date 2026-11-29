"""暗房放大补照单 Flask 应用。

功能：
- 配置至多 4x4 格相纸，每格目标 0..12 秒；
- 定义至多 8 块遮片各自露出的格子；
- 调用 solver 给出照光次数最少、各格恰好达标的补照单；
- 登记操作者实际使用的遮片与整秒数，据此重算补照单；
- 无解时撤下旧单并提示，实照记录始终保留；
- 已超过目标的格子醒目标出。
状态以 JSON 持久化，默认写到环境变量 STATE_FILE 指定的文件。
"""

import json
import os
import threading
from pathlib import Path

from flask import (
    Flask,
    flash,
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
    return {
        "rows": rows,
        "cols": cols,
        "targets": targets,
        "masks": clean_masks,
        "logs": clean_logs,
        "next_log_id": next_id,
    }


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_FILE)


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
    return render_template("index.html", state=state, **view)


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


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
