"""날씨 예보 어댑터: (위도, 경도) → 날짜별 예보. OpenWeatherMap 무료 5일 예보(3시간 단위)를 하루 단위로 묶는다.

서버의 나머지 코드는 WeatherForecaster 인터페이스만 안다. 테스트에서는 가짜로 바꾼다.
좌표는 여행 장소의 위치다. 사람의 위치를 받지 않는다(ADR-0003).
"""

import datetime as dt
import logging
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal, Protocol

import httpx

from app.storage import describe

logger = logging.getLogger(__name__)

Condition = Literal["clear", "clouds", "rain", "drizzle", "thunder", "snow", "mist"]


@dataclass(frozen=True)
class DailyForecast:
    date: dt.date  # 그 장소의 현지 날짜
    temp_min: float
    temp_max: float
    condition: Condition
    description: str  # 예: "약한 비"
    # 그날 가장 높은 강수 확률(0~1)
    precipitation_chance: float
    # 하루 중 일부 시간대만 예보가 있다(오늘의 지난 시간, 예보 마지막 날). 최고·최저 기온이 하루 전체가 아니다.
    partial: bool = False


class WeatherUnavailable(Exception):
    """예보를 받지 못했다(키 없음, 네트워크, 할당량 초과)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        # 원인은 Render 로그에서 본다. 키 값은 담기지 않는다.
        logger.warning("날씨 예보 실패: %s", reason)


class WeatherForecaster(Protocol):
    def forecast(self, latitude: float, longitude: float) -> list[DailyForecast]:
        """앞으로 며칠의 날짜별 예보. 예보가 없는 날짜는 빠진다."""
        ...


def condition_of(weather_id: int) -> Condition:
    """OpenWeatherMap 날씨 코드(https://openweathermap.org/weather-conditions) → 앱이 쓰는 종류."""
    if 200 <= weather_id < 300:
        return "thunder"
    if 300 <= weather_id < 400:
        return "drizzle"
    if 500 <= weather_id < 600:
        return "rain"
    if 600 <= weather_id < 700:
        return "snow"
    if 700 <= weather_id < 800:
        return "mist"
    if weather_id == 800:
        return "clear"
    return "clouds"


# 날씨 코드별 문구. OpenWeatherMap의 한국어 번역("온흐림" 등)이 어색해서 직접 붙인다.
_DESCRIPTIONS: dict[int, str] = {
    300: "약한 이슬비", 301: "이슬비", 302: "강한 이슬비", 310: "약한 이슬비", 311: "이슬비", 312: "강한 이슬비",
    313: "소나기", 314: "강한 소나기", 321: "소나기",
    500: "약한 비", 501: "비", 502: "강한 비", 503: "매우 강한 비", 504: "폭우", 511: "어는 비",
    520: "약한 소나기", 521: "소나기", 522: "강한 소나기", 531: "소나기",
    600: "약한 눈", 601: "눈", 602: "많은 눈", 611: "진눈깨비", 612: "약한 진눈깨비", 613: "진눈깨비",
    615: "비와 눈", 616: "비와 눈", 620: "약한 눈", 621: "눈", 622: "많은 눈",
    701: "옅은 안개", 711: "연기", 721: "연무", 731: "모래바람", 741: "안개", 751: "모래바람",
    761: "황사", 762: "화산재", 771: "돌풍", 781: "토네이도",
    800: "맑음", 801: "구름 조금", 802: "구름 많음", 803: "흐림", 804: "흐림",
}
_FALLBACK: dict[Condition, str] = {
    "thunder": "뇌우", "drizzle": "이슬비", "rain": "비", "snow": "눈", "mist": "안개", "clear": "맑음", "clouds": "흐림",
}


def description_of(weather_id: int) -> str:
    return _DESCRIPTIONS.get(weather_id) or _FALLBACK[condition_of(weather_id)]


def daily_from_slots(slots: list[dict], utc_offset_s: int) -> list[DailyForecast]:
    """3시간 단위 예보를 현지 날짜별로 묶는다. 날씨 종류와 설명은 현지 정오에 가장 가까운 칸을 쓴다.

    새벽(3시 전)부터 저녁(18시 이후)까지 칸이 없으면 일부 시간대만 있는 날(partial)이다.
    """
    by_date: dict[dt.date, list[tuple[dt.datetime, dict]]] = defaultdict(list)
    for slot in slots:
        local = dt.datetime.fromtimestamp(slot["dt"], dt.UTC) + dt.timedelta(seconds=utc_offset_s)
        by_date[local.date()].append((local, slot))
    days = []
    for date, entries in sorted(by_date.items()):
        _, noon = min(entries, key=lambda e: abs(e[0].hour * 60 + e[0].minute - 12 * 60))
        weather = noon["weather"][0]
        hours = [local.hour + local.minute / 60 for local, _ in entries]
        days.append(DailyForecast(
            date=date,
            temp_min=min(s["main"]["temp_min"] for _, s in entries),
            temp_max=max(s["main"]["temp_max"] for _, s in entries),
            condition=condition_of(weather["id"]),
            description=description_of(weather["id"]),
            precipitation_chance=max(s.get("pop", 0.0) for _, s in entries),
            partial=min(hours) >= 3 or max(hours) < 18,
        ))
    return days


class OpenWeatherForecaster:
    URL = "https://api.openweathermap.org/data/2.5/forecast"
    # 예보는 3시간마다 바뀐다. 같은 곳을 여러 멤버가 열어도 무료 한도(하루 1,000건)를 넘지 않게 잠시 기억한다.
    CACHE_TTL_S = 60 * 60

    def __init__(self, api_key: str, client: httpx.Client | None = None, clock=time.monotonic):
        self._key = api_key
        self._client = client or httpx.Client(timeout=5.0)
        self._clock = clock
        self._cache: dict[tuple[float, float], tuple[float, list[DailyForecast]]] = {}
        self._lock = threading.Lock()

    def forecast(self, latitude: float, longitude: float) -> list[DailyForecast]:
        if not self._key:
            raise WeatherUnavailable("OPENWEATHER_API_KEY가 설정되지 않았습니다.")
        # 약 1km 안은 같은 곳으로 보고 한 번만 묻는다.
        key = (round(latitude, 2), round(longitude, 2))
        now = self._clock()
        with self._lock:
            cached = self._cache.get(key)
        if cached and now - cached[0] < self.CACHE_TTL_S:
            return cached[1]
        try:
            response = self._client.get(self.URL, params={
                "lat": key[0], "lon": key[1], "units": "metric", "appid": self._key,
            })
            response.raise_for_status()
            body = response.json()
            days = daily_from_slots(body["list"], body["city"]["timezone"])
        except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
            raise WeatherUnavailable(describe(exc).replace(self._key, "***")) from exc
        with self._lock:
            # 오래된 항목이 쌓이지 않게 기한이 지난 것은 지운다.
            self._cache = {k: v for k, v in self._cache.items() if now - v[0] < self.CACHE_TTL_S}
            self._cache[key] = (now, days)
        return days
