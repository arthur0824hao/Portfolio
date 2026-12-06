"""Themes router — file-based drop-in themes (finch-355 Q1=B theme-as-file).

Obsidian-式: 丟一個 css 進 static/themes/<name>.css → 本端點掃出 → 前端下拉「檔案主題」選即套用
(applyTheme fetch /static/themes/<name>.css 注入 managed <style>)。新主題 = 丟檔, 不動 JS/後端。

Endpoint (server.py include_router; require_login injected):
  GET /api/themes/list   → {themes:[{name, file}]}  (掃 static/themes/*.css)
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

# themes.py 在 backend/routes/ → website/static/themes 需上溯 3 層(routes→backend→website)。
THEMES_DIR = Path(__file__).resolve().parent.parent.parent / "static" / "themes"


def create_themes_router(require_login):
    router = APIRouter()

    @router.get("/api/themes/list")
    def list_themes(request: Request) -> JSONResponse:
        require_login(request)
        out = []
        if THEMES_DIR.is_dir():
            for p in sorted(THEMES_DIR.glob("*.css")):
                out.append({"name": p.stem, "file": f"/static/themes/{p.name}"})
        return JSONResponse({"themes": out})

    return router
