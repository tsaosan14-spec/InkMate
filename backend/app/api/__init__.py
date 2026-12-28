"""后端 HTTP API 路由包。"""

from app.api.notes import router as notes_router

__all__ = ["notes_router"]
