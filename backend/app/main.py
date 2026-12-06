from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings

settings = get_settings()

app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="Visual Spatial Note Tutor API",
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
