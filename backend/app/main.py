import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware

from app.auth import AuthVerifier, SupabaseJwtVerifier
from app.auth_admin import AuthAdmin, SupabaseAuthAdmin
from app.config import Settings, load_settings
from app.db import make_sessionmaker
from app.errors import install_error_handlers
from app.request_log import install_request_log
from app.gemini import GeminiPlanSuggester, PlanSuggester
from app.places import purge_expired_google_coords, refresh_places
from app.place_search import GooglePlaceSearcher, KakaoPlaceSearcher, PlaceSearcher
from app.receipt_reader import GeminiReceiptReader, ReceiptReader
from app.storage import ObjectStorage, SupabaseStorage
from app.weather import OpenWeatherForecaster, WeatherForecaster
from app.routers import expense_places, expenses, friends, health, links, map, me, members, photos, planner, receipts, settlement, suggestions, transfers, trips, weather


# 서버 로그(Render Logs)에 app.* 의 INFO(예: Gemini 응답 시간)를 남긴다. httpx의 요청마다 찍히는 줄은 끈다.
logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s - %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)


logger = logging.getLogger(__name__)

# 장소 정보를 다시 받는 작업의 간격(Google 좌표 기한·카카오 최신 유지, ADR 0006). 무료 Render는 쉬다가 깨어나므로, 시작할 때도 한 번 돈다.
COORDS_JOB_INTERVAL_S = 3600


def _refresh_coords_once(app: FastAPI) -> None:
    session = app.state.sessionmaker()
    try:
        refresh_places(session, {"google": app.state.overseas_place_searcher, "kakao": app.state.place_searcher})
        purge_expired_google_coords(session)
    finally:
        session.close()


async def _coords_job(app: FastAPI) -> None:
    while True:
        try:
            await run_in_threadpool(_refresh_coords_once, app)
        except Exception:
            logger.exception("장소 갱신 실패")
        await asyncio.sleep(COORDS_JOB_INTERVAL_S)


def create_app(
    *,
    settings: Settings | None = None,
    auth_verifier: AuthVerifier | None = None,
    place_searcher: PlaceSearcher | None = None,
    overseas_place_searcher: PlaceSearcher | None = None,
    plan_suggester: PlanSuggester | None = None,
    storage: ObjectStorage | None = None,
    receipt_reader: ReceiptReader | None = None,
    auth_admin: AuthAdmin | None = None,
    weather_forecaster: WeatherForecaster | None = None,
    background_jobs: bool = True,
) -> FastAPI:
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(_coords_job(app)) if background_jobs and app.state.sessionmaker else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="Travel Together API", version="0.1.0", lifespan=lifespan)
    app.state.sessionmaker = (
        make_sessionmaker(settings.database_url) if settings.database_url else None
    )
    app.state.auth_verifier = auth_verifier or SupabaseJwtVerifier(
        settings.supabase_url, settings.supabase_jwt_secret
    )
    app.state.place_searcher = place_searcher or KakaoPlaceSearcher(settings.kakao_rest_api_key)
    app.state.overseas_place_searcher = overseas_place_searcher or GooglePlaceSearcher(settings.google_places_api_key)
    app.state.plan_suggester = plan_suggester or GeminiPlanSuggester(settings.gemini_api_key, settings.gemini_model)
    app.state.storage = storage or SupabaseStorage(settings.supabase_url, settings.supabase_service_role_key, settings.storage_bucket)
    app.state.receipt_reader = receipt_reader or GeminiReceiptReader(settings.gemini_api_key, settings.gemini_model)
    app.state.weather_forecaster = weather_forecaster or OpenWeatherForecaster(settings.openweather_api_key)
    app.state.auth_admin = auth_admin or SupabaseAuthAdmin(settings.supabase_url, settings.supabase_service_role_key)
    # 웹 버전(EAS Hosting의 *.expo.app, PC에서 띄운 localhost)이 브라우저에서 API를 부를 수 있게 한다.
    # 로그인은 쿠키가 아니라 Authorization 헤더라 credentials는 허용하지 않는다.
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"https://[a-z0-9-]+\.expo\.app|http://localhost(:\d+)?",
        allow_methods=["*"],
        allow_headers=["*"],
    )
    install_error_handlers(app)
    install_request_log(app)
    app.include_router(health.router)
    app.include_router(links.router)
    app.include_router(me.router)
    app.include_router(trips.router)
    app.include_router(members.router)
    app.include_router(friends.router)
    app.include_router(expense_places.router)  # expenses보다 먼저(경로 충돌)
    app.include_router(expenses.router)
    app.include_router(settlement.router)
    app.include_router(transfers.router)
    app.include_router(planner.router)
    app.include_router(suggestions.router)
    app.include_router(photos.router)
    app.include_router(receipts.router)
    app.include_router(map.router)
    app.include_router(weather.router)
    return app


app = create_app()
