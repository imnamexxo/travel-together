"""여행 날짜별 날씨 예보: 장소 고르기, 예보 범위, 실패, OpenWeatherMap 응답 묶기와 기억."""

import datetime as dt
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.weather import DailyForecast, OpenWeatherForecaster, WeatherUnavailable, condition_of, daily_from_slots, description_of
from tests.conftest import bearer

TODAY = dt.datetime.now(ZoneInfo("Asia/Seoul")).date()
JEJU = (33.5, 126.5)
BUSAN = (35.1, 129.0)


def day(offset: int) -> dt.date:
    return TODAY + dt.timedelta(days=offset)


def sunny(date: dt.date, high: float = 20.0) -> DailyForecast:
    return DailyForecast(date, high - 8, high, "clear", "맑음", 0.1)


@pytest.fixture
def make_trip(client, auth, places):
    places.add("1", "동문시장", lat=JEJU[0], lng=JEJU[1])
    places.add("2", "해운대", lat=BUSAN[0], lng=BUSAN[1])

    def make(start: int, end: int, plans: list[tuple[int, str, str]] = ()):
        token, _ = auth.add_user(display_name="민지")
        trip = {"name": "여행", "start_date": day(start).isoformat(), "end_date": day(end).isoformat()}
        trip_id = client.post("/trips", json=trip, headers=bearer(token)).json()["id"]
        for offset, kakao_id, name in plans:
            body = {"date": day(offset).isoformat(), "title": name, "place": {"source_place_id": kakao_id, "name": name}}
            assert client.post(f"/trips/{trip_id}/plan-items", json=body, headers=bearer(token)).status_code == 201
        return trip_id, bearer(token)

    return make


def test_each_day_uses_that_days_first_place(client, weather, make_trip):
    trip_id, h = make_trip(0, 2, [(0, "1", "동문시장"), (1, "2", "해운대"), (1, "1", "동문시장")])
    weather.by_spot[JEJU] = [sunny(day(0), 15), sunny(day(1), 16), sunny(day(2), 17)]
    weather.by_spot[BUSAN] = [sunny(day(1), 22)]

    body = client.get(f"/trips/{trip_id}/weather", headers=h).json()

    # 둘째 날은 첫 장소인 부산, 일정이 없는 셋째 날은 여행의 첫 장소인 제주
    assert [(d["date"], d["temp_max"]) for d in body] == [(day(0).isoformat(), 15), (day(1).isoformat(), 22), (day(2).isoformat(), 17)]
    assert body[0] | {"date": None} == {
        "date": None, "condition": "clear", "description": "맑음", "temp_min": 7, "temp_max": 15, "precipitation_chance": 0.1,
        "partial": False,
    }
    # 같은 곳은 한 번만 묻는다
    assert sorted(weather.requests) == sorted([JEJU, BUSAN])


def test_days_beyond_forecast_are_left_out(client, weather, make_trip):
    trip_id, h = make_trip(4, 9, [(4, "1", "동문시장")])
    weather.by_spot[JEJU] = [sunny(day(4)), sunny(day(5))]

    body = client.get(f"/trips/{trip_id}/weather", headers=h).json()

    assert [d["date"] for d in body] == [day(4).isoformat(), day(5).isoformat()]


def test_far_or_past_trip_does_not_ask(client, weather, make_trip):
    far, h1 = make_trip(30, 32, [(30, "1", "동문시장")])
    past, h2 = make_trip(-5, -2, [(-5, "1", "동문시장")])

    assert client.get(f"/trips/{far}/weather", headers=h1).json() == []
    assert client.get(f"/trips/{past}/weather", headers=h2).json() == []
    assert weather.requests == []


def test_trip_without_places_has_no_weather(client, weather, make_trip):
    trip_id, h = make_trip(0, 1)

    assert client.get(f"/trips/{trip_id}/weather", headers=h).json() == []
    assert weather.requests == []


def test_forecast_failure_is_502(client, weather, make_trip):
    trip_id, h = make_trip(0, 1, [(0, "1", "동문시장")])
    weather.unavailable = True

    response = client.get(f"/trips/{trip_id}/weather", headers=h)

    assert response.status_code == 502
    assert response.json()["code"] == "weather_unavailable"


def test_only_members_see_weather(client, auth, make_trip):
    trip_id, _ = make_trip(0, 1, [(0, "1", "동문시장")])
    stranger, _ = auth.add_user(display_name="남")

    assert client.get(f"/trips/{trip_id}/weather", headers=bearer(stranger)).status_code == 404


# --- OpenWeatherMap 어댑터 ---

def slot(local: str, offset_h: int, *, low: float, high: float, weather_id: int = 800, pop: float = 0.0) -> dict:
    when = dt.datetime.fromisoformat(local).replace(tzinfo=dt.timezone(dt.timedelta(hours=offset_h)))
    return {"dt": int(when.timestamp()), "main": {"temp_min": low, "temp_max": high},
            "weather": [{"id": weather_id, "description": f"코드{weather_id}"}], "pop": pop}


def test_slots_are_grouped_by_local_date():
    slots = [
        slot("2026-12-08T21:00", 9, low=3, high=5),
        slot("2026-12-09T00:00", 9, low=1, high=2, pop=0.2),
        slot("2026-12-09T12:00", 9, low=6, high=9, weather_id=500, pop=0.7),
        slot("2026-12-09T21:00", 9, low=7, high=10, weather_id=803),
        slot("2026-12-10T00:00", 9, low=4, high=6, weather_id=803),
        slot("2026-12-10T12:00", 9, low=4, high=8, weather_id=803),
    ]

    days = daily_from_slots(slots, 9 * 3600)

    assert days == [
        # 밤 칸만 있는 오늘은 일부 시간대
        DailyForecast(dt.date(2026, 12, 8), 3, 5, "clear", "맑음", 0.0, partial=True),
        # 날씨 종류는 정오 칸, 기온·강수 확률은 하루 전체
        DailyForecast(dt.date(2026, 12, 9), 1, 10, "rain", "약한 비", 0.7, partial=False),
        # 저녁 전에 끝나는 예보 마지막 날도 일부 시간대
        DailyForecast(dt.date(2026, 12, 10), 4, 8, "clouds", "흐림", 0.0, partial=True),
    ]


@pytest.mark.parametrize("code, expected", [(801, "구름 조금"), (804, "흐림"), (502, "강한 비"), (622, "많은 눈"), (232, "뇌우"), (899, "흐림")])
def test_descriptions_are_our_own_wording(code, expected):
    assert description_of(code) == expected


@pytest.mark.parametrize("code, expected", [(211, "thunder"), (301, "drizzle"), (502, "rain"), (601, "snow"), (741, "mist"), (800, "clear"), (804, "clouds")])
def test_condition_codes(code, expected):
    assert condition_of(code) == expected


def _forecaster(handler, clock=lambda: 0.0, key="secret-key"):
    return OpenWeatherForecaster(key, client=httpx.Client(transport=httpx.MockTransport(handler)), clock=clock)


def test_forecaster_remembers_nearby_spot_for_an_hour():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(dict(request.url.params))
        return httpx.Response(200, json={"city": {"timezone": 32400}, "list": [slot("2026-12-09T12:00", 9, low=1, high=2)]})

    now = [0.0]
    forecaster = _forecaster(handler, clock=lambda: now[0])

    first = forecaster.forecast(33.4996, 126.5312)
    assert forecaster.forecast(33.5004, 126.5291) == first  # 반올림하면 같은 곳
    now[0] = 3601
    forecaster.forecast(33.4996, 126.5312)

    assert len(calls) == 2
    assert calls[0] | {"appid": None} == {"lat": "33.5", "lon": "126.53", "units": "metric", "appid": None}


def test_forecaster_failure_hides_key():
    forecaster = _forecaster(lambda request: httpx.Response(401, json={"message": "Invalid API key"}))

    with pytest.raises(WeatherUnavailable) as caught:
        forecaster.forecast(*JEJU)

    assert "secret-key" not in str(caught.value)


def test_forecaster_without_key():
    with pytest.raises(WeatherUnavailable):
        _forecaster(lambda request: httpx.Response(200), key="").forecast(*JEJU)
