"""여행 날짜별 날씨 예보.

그날 일정의 첫 장소(좌표가 있는 것) 기준으로 예보를 준다. 그날 장소가 없으면 여행의 첫 장소를 쓴다.
예보는 앞으로 5일 정도만 있으므로, 그 밖의 날짜와 장소가 하나도 없는 여행은 목록에서 빠진다.
"""

import datetime as dt
import uuid
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import AuthenticatedUser, get_current_user
from app.db import get_session
from app.errors import ERROR_RESPONSES, ApiError, ErrorResponse
from app.models import Place, PlanItem, Trip
from app.permissions import require_member
from app.weather import Condition, DailyForecast, WeatherForecaster, WeatherUnavailable

router = APIRouter(prefix="/trips/{trip_id}", tags=["weather"], responses=ERROR_RESPONSES)

KST = ZoneInfo("Asia/Seoul")
# 무료 예보가 닿는 날(오늘 포함 6일). 이보다 먼 날짜만 있으면 예보를 묻지 않는다.
FORECAST_DAYS = 6


class DayWeather(BaseModel):
    date: dt.date
    condition: Condition
    description: str
    temp_min: float
    temp_max: float
    # 0~1
    precipitation_chance: float
    # 하루 중 일부 시간대(예: 오늘의 남은 시간)만 예보가 있어 최고·최저가 하루 전체 값이 아니다.
    partial: bool


def get_forecaster(request: Request) -> WeatherForecaster:
    return request.app.state.weather_forecaster


@router.get("/weather", responses={
    404: {"model": ErrorResponse, "description": "여행 없음"},
    502: {"model": ErrorResponse, "description": "날씨 예보 실패"},
})
def trip_weather(
    trip_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: Session = Depends(get_session),
    forecaster: WeatherForecaster = Depends(get_forecaster),
) -> list[DayWeather]:
    """예보가 있는 여행 날짜만 날짜순으로 준다."""
    require_member(session, trip_id, user)
    trip = session.get(Trip, trip_id)
    today = dt.datetime.now(KST).date()
    first = max(trip.start_date, today)
    last = min(trip.end_date, today + dt.timedelta(days=FORECAST_DAYS - 1))
    if first > last:
        return []

    rows = session.execute(
        select(PlanItem.date, Place.latitude, Place.longitude)
        .join(Place, PlanItem.place_id == Place.id)
        .where(PlanItem.trip_id == trip_id, Place.latitude.is_not(None), Place.longitude.is_not(None))
        .order_by(PlanItem.date, PlanItem.position)
    ).all()
    if not rows:
        return []
    fallback = (rows[0].latitude, rows[0].longitude)
    spot_of: dict[dt.date, tuple[float, float]] = {}
    for row in rows:
        spot_of.setdefault(row.date, (row.latitude, row.longitude))

    forecasts: dict[tuple[float, float], dict[dt.date, DailyForecast]] = {}
    result = []
    day = first
    while day <= last:
        spot = spot_of.get(day, fallback)
        if spot not in forecasts:
            try:
                forecasts[spot] = {f.date: f for f in forecaster.forecast(*spot)}
            except WeatherUnavailable:
                raise ApiError(502, "weather_unavailable", "날씨 예보를 받지 못했습니다. 잠시 후 다시 시도해 주세요.")
        found = forecasts[spot].get(day)
        if found:
            result.append(DayWeather(
                date=day, condition=found.condition, description=found.description,
                temp_min=found.temp_min, temp_max=found.temp_max, precipitation_chance=found.precipitation_chance, partial=found.partial,
            ))
        day += dt.timedelta(days=1)
    return result
