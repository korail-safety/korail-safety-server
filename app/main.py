from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.config import settings
from app.core.errors import register_error_handlers
from apscheduler.schedulers.background import BackgroundScheduler
from app.services.job_recovery import fail_interrupted_jobs, fail_stale_jobs

scheduler = BackgroundScheduler()

@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    if settings.is_production:
        unsafe_defaults = {
            "internal_api_token": settings.internal_api_token,
            "secret_key": settings.secret_key,
            "admin_signup_code": settings.admin_signup_code,
        }
        for name, value in unsafe_defaults.items():
            if value == "change-me":
                raise RuntimeError(f"{name}이(가) 기본값('change-me')입니다. 배포 전 .env에서 반드시 변경하세요.")
    # 서버가 켜질 때: 재시작으로 끊긴 AI 작업(IN_PROGRESS)을 실패로 바꾼다
    fail_interrupted_jobs()
    scheduler.add_job(fail_stale_jobs, "interval", minutes=5)
    scheduler.start()
    yield
    scheduler.shutdown()

app = FastAPI(
    title="Korail Safety API",
    description="생성형 AI 기반 철도 안전교육 영상 자동화 서비스 API",
    version="0.1.0",
    # 배포 환경에서는 API 문서 페이지를 숨긴다
    docs_url=None if settings.is_production else "/docs",
    redoc_url=None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.frontend_origins,
    # 로그인 쿠키를 주고받기 위해 필요
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

register_error_handlers(app)
app.include_router(api_router)
