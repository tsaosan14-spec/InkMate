"""墨伴 InkMate V1.9.0 FastAPI 应用入口。

本地开发启动命令（在项目根目录执行）：
    python -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 18000 --reload
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.backup import router as backup_router
from app.api.export import router as export_router
from app.api.mobile import router as mobile_router
from app.api.notes import router as notes_router
from app.config import FRONTEND_DIR

app = FastAPI(
    title="墨伴 InkMate API",
    version="1.9.0",
    description="手写笔记四色智能批注工作台 V1.9.0 后端接口（支持原生 Windows OCR 词级精准锚定、左右双侧零重叠图外排布、暗底标识与黑底霓虹荧光笔、双档/多源 AI、智能页摘要与考点标签、Token 透明统计、局部精批、单条追问、手机扫码传图、整本多页 PDF 导出与本地磁盘备份保险箱）。",
)

# 允许本地及同局域网开发调试跨域访问
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_frontend_no_cache_headers(request: Request, call_next):
    """对前端入口页面与 JS/CSS 静态模块统一禁用浏览器强缓存，避免升级重启后加载旧版 ES Module。"""
    response = await call_next(request)
    path = request.url.path
    if path in ("/", "/mobile.html") or path.startswith(("/js/", "/css/")):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response

# 挂载笔记批注、手机扫码传图、整本 PDF 导出与本地磁盘备份保险箱路由
app.include_router(notes_router)
app.include_router(mobile_router)
app.include_router(export_router)
app.include_router(backup_router)

# 挂载前端静态资源目录（check_dir=False 避免静态目录未就绪时导入报错）
app.mount(
    "/css",
    StaticFiles(directory=str(FRONTEND_DIR / "css"), check_dir=False),
    name="css",
)
app.mount(
    "/js",
    StaticFiles(directory=str(FRONTEND_DIR / "js"), check_dir=False),
    name="js",
)


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    """根路径返回前端工作台首页 index.html。"""
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.is_file():
        raise HTTPException(
            status_code=404,
            detail="未找到前端入口文件 frontend/index.html，请确认前端文件已就位。",
        )
    return FileResponse(index_path)


@app.get("/mobile.html", include_in_schema=False)
def serve_mobile_page() -> FileResponse:
    """返回手机扫码拍照秒传页面 mobile.html。"""
    mobile_path = FRONTEND_DIR / "mobile.html"
    if not mobile_path.is_file():
        raise HTTPException(
            status_code=404,
            detail="未找到手机传图页面 frontend/mobile.html，请确认前端文件已就位。",
        )
    return FileResponse(mobile_path)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=18000, reload=True)
