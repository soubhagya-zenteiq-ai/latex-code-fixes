from fastapi import APIRouter

from app.api.v1.routes import latex

api_router = APIRouter()
api_router.include_router(latex.router, prefix="/latex", tags=["courses"])
