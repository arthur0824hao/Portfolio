"""ep-paper-run-preflight.py — EP paper-run 啟動前的三坑收斂檢查 (Lark.EP.PaperRunPreflightConverge.20260709).

收斂 Corvus 在 2026-07-05 一輪 D6v5 paper_train 交付中，各耗一次完整 run 才浮現的三個 post-run gate
坑（commits 81f265a / fdac828 / 273e824，見 note/ICD/standing/STANDING-LARK-EP/note.md
「3 sequential post-run gates 修復」段落）——把它們從「run 完才發現」搬到「run 前 fail-fast」：

  1. env-path-absolute:      所有涉及路徑的 env var 必須是絕對路徑（相對路徑在 worker cwd 漂移後解析到錯誤位置）。
  2. score_export.path 歸屬: 匯出分數的落點必須落在宣告的 upload/sync-required 目錄集合內
                              （否則 sync-results 不會撿到，score 停留在本地成孤兒產物）。
  3. 宣告 vectors 真落 local: preflight 宣告會用到的向量/特徵檔案，run 前先驗證檔案確實存在本地
                              （避免 run 中途才因缺檔 crash，浪費一次完整 GPU run 的時間/金錢）。

三項任一失敗即 fail-fast 並列出具體錯誤路徑（不是只報第一個錯誤 —— 一次列全，省下三次 run 才三次踩坑）。

CLI:
    python3 ep-paper-run-preflight.py --config <path-to-json>
    exit 0 = 全部通過；exit 1 = 至少一項失敗（stderr 印出全部具體錯誤路徑）

Config JSON schema:
{
  "env_path_vars": ["WORK_ROOT", "OUTPUT_DIR", ...],          # 這些 env var 的值必須是絕對路徑
  "score_export_path": "/abs/path/to/score_export.json",       # 若無 score export 步驟可省略/null
  "sync_required_roots": ["/abs/upload/root", "/abs/sync/root"],
  "declared_vectors": ["/abs/path/to/vec1.npy", ...]            # 若無宣告向量可省略/空陣列
}

無 config 檔案的呼叫端可直接 import 三個 check_* 函式各自呼叫（沒有 CLI/JSON 依賴需求時）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field


class PreflightError(Exception):
    """Raised by run_preflight() carrying every failing check's detail (fail-fast, not fail-first)."""

    def __init__(self, failures: "list[str]"):
        self.failures = failures
        super().__init__("; ".join(failures))


@dataclass
class PreflightConfig:
    env_path_vars: "list[str]" = field(default_factory=list)
    score_export_path: "str | None" = None
    sync_required_roots: "list[str]" = field(default_factory=list)
    declared_vectors: "list[str]" = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> "PreflightConfig":
        return cls(
            env_path_vars=list(d.get("env_path_vars", [])),
            score_export_path=d.get("score_export_path"),
            sync_required_roots=list(d.get("sync_required_roots", [])),
            declared_vectors=list(d.get("declared_vectors", [])),
        )


# --- 坑 1: env-path-absolute --------------------------------------------------

def check_env_paths_absolute(env_path_vars, env=None):
    """回傳 (var_name, raw_value) 的 list，凡值存在但非絕對路徑者列入。缺失的 var 不算失敗（由呼叫端另決定是否必要）。"""
    env = os.environ if env is None else env
    offenders = []
    for name in env_path_vars:
        value = env.get(name)
        if value is None or value == "":
            continue
        if not os.path.isabs(value):
            offenders.append((name, value))
    return offenders


# --- 坑 2: score_export.path 歸屬 upload/sync-required ------------------------

def check_score_export_path(score_export_path, sync_required_roots):
    """score_export_path 必須是 sync_required_roots 其中之一的子路徑（或等於該根）。
    score_export_path 為 None/空字串代表此 run 無 score export 步驟 — 視為不適用，不算失敗。
    有 score_export_path 但 sync_required_roots 為空 — 一律判失敗（無法歸屬任何 upload/sync 目錄）。
    回傳 True 表示過關；False 表示歸屬失敗。
    """
    if not score_export_path:
        return True
    if not sync_required_roots:
        return False
    norm_export = os.path.normpath(score_export_path)
    for root in sync_required_roots:
        norm_root = os.path.normpath(root)
        if norm_export == norm_root or norm_export.startswith(norm_root + os.sep):
            return True
    return False


# --- 坑 3: 宣告 vectors 真落 local --------------------------------------------

def check_vectors_local(declared_vectors):
    """回傳不存在本地的 vector 路徑 list（存在=過關,不存在=收進 offenders）。"""
    return [p for p in declared_vectors if not os.path.isfile(p)]


# --- 彙整 fail-fast 入口 --------------------------------------------------------

def run_preflight(config: PreflightConfig) -> None:
    """三項全檢，任一失敗即彙整所有具體錯誤路徑丟 PreflightError（不是遇第一個就短路報單一錯誤）。"""
    failures: "list[str]" = []

    path_offenders = check_env_paths_absolute(config.env_path_vars)
    for name, value in path_offenders:
        failures.append(f"env-path-absolute: {name}={value!r} 非絕對路徑")

    if not check_score_export_path(config.score_export_path, config.sync_required_roots):
        failures.append(
            f"score_export.path 歸屬: {config.score_export_path!r} 不在宣告的 "
            f"sync_required_roots={config.sync_required_roots!r} 任一目錄內"
        )

    vector_offenders = check_vectors_local(config.declared_vectors)
    for p in vector_offenders:
        failures.append(f"宣告vectors真落local: {p!r} 本地檔案不存在")

    if failures:
        raise PreflightError(failures)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="path to preflight JSON config")
    args = parser.parse_args(argv)

    with open(args.config, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    config = PreflightConfig.from_dict(raw)

    try:
        run_preflight(config)
    except PreflightError as exc:
        print("ep-paper-run-preflight FAILED:", file=sys.stderr)
        for line in exc.failures:
            print(f"  - {line}", file=sys.stderr)
        return 1

    print("ep-paper-run-preflight: all 3 gates PASS.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
