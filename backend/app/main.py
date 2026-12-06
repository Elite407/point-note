from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.db import init_db

settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Ensure local storage directories and SQLite schema exist on startup."""
    settings.ensure_directories()
    init_db(settings.db_path)
    yield


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="Visual Spatial Note Tutor API",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health_check() -> dict[str, str]:
    """Basic readiness probe confirming configuration and directories are active."""
    return {
        "status": "ok",
        "app": settings.app_name,
        "gemini_configured": "yes" if bool(settings.gemini_api_key) else "no",
    }
