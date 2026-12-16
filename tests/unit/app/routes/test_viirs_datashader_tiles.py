import io
import logging
import threading
import time
from datetime import date

import pyarrow as pa
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.routes.nasa_viirs_fire_alerts import datashader_tiles as route
from app.utils.viirs_points import IcebergAlerts, PointsStore

PREFIX = "/nasa_viirs_fire_alerts/datashader"
TILES = f"{PREFIX}/dynamic"
# zoom 10 tile holding the alerts below
TILE = "10/575/547"

ALERTS = [
    (-12.30001, 22.30001, "2026-11-10", "1210", "n"),
    (-12.30001, 22.30001, "2026-11-16", "0130", "h"),
    (-12.30002, 22.30002, "2026-08-01", "0005", "n"),
    (-12.35, 22.4, "2026-10-20", "0900", "n"),
]


class FixedAlerts(IcebergAlerts):
    """Fixed alerts instead of an Iceberg table's, or none when the table
    can't be read."""

    def __init__(self, alerts):
        self.alerts = alerts

    def __str__(self):
        return "fixed alerts"

    def version(self, loaded):
        return "1"

    def read(self, version):
        if self.alerts is None:
            raise ConnectionError("alerts table unavailable")
        return pa.table(
            {
                "latitude": [a[0] for a in self.alerts],
                "longitude": [a[1] for a in self.alerts],
                "acq_date": pa.array([date.fromisoformat(a[2]) for a in self.alerts]),
                "acq_time": [a[3] for a in self.alerts],
                "confidence": [a[4] for a in self.alerts],
            }
        )


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    store = PointsStore(FixedAlerts(ALERTS), str(tmp_path / "cache"))
    store.current(wait=True)  # loaded, as after the startup warm-up
    monkeypatch.setattr(route, "_store", store)
    app = FastAPI()
    app.include_router(route.router)
    return TestClient(app)


def image(response) -> Image.Image:
    return Image.open(io.BytesIO(response.content))


def drawn_pixels(response) -> int:
    alpha = image(response).getchannel("A")
    return sum(1 for value in alpha.getdata() if value)


def test_tile_is_a_png_cached_for_an_hour(client):
    response = client.get(f"{TILES}/{TILE}.png")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"] == "max-age=3600"
    assert image(response).size == (256, 256)


def test_retina_tile_is_512_pixels(client):
    response = client.get(f"{TILES}/10/575/547@2x.png")

    assert image(response).size == (512, 512)


def test_tiles_draw_only_the_requested_dates(client):
    august = client.get(f"{TILES}/{TILE}.png?start_date=2026-08-01&end_date=2026-08-01")
    september = client.get(
        f"{TILES}/{TILE}.png?start_date=2026-09-01&end_date=2026-09-30"
    )

    assert drawn_pixels(august) > 0
    assert drawn_pixels(september) == 0


def test_tiles_without_dates_draw_the_default_date_range(client):
    default = client.get(f"{TILES}/{TILE}.png")
    default_range = client.get(
        f"{TILES}/{TILE}.png?start_date=2026-10-17&end_date=2026-11-15"
    )
    last_week = client.get(
        f"{TILES}/{TILE}.png?start_date=2026-11-09&end_date=2026-11-15"
    )

    assert default.content == default_range.content
    assert drawn_pixels(default) > drawn_pixels(last_week)


def test_tiles_without_dates_leave_out_the_newest_date(client):
    # the only high-confidence alert is on the newest date
    high = f"{TILES}/{TILE}.png?high_confidence_only=true"

    assert drawn_pixels(client.get(high)) == 0
    assert drawn_pixels(client.get(f"{high}&end_date=2026-11-16")) > 0


def test_more_than_90_days_needs_force_date_range(client):
    url = f"{TILES}/{TILE}.png?start_date=2026-01-01&end_date=2026-11-16"

    assert client.get(url).status_code == 403
    assert client.get(url + "&force_date_range=true").status_code == 200


def test_tile_outside_the_grid_is_rejected(client):
    assert client.get(f"{TILES}/2/4/0.png").status_code == 400


def test_default_date_range_is_the_30_days_before_the_newest_alert_date(client):
    response = client.get(f"{PREFIX}/default_date_range")

    assert response.json() == {
        "data": {"start_date": "2026-10-17", "end_date": "2026-11-15"},
        "status": "success",
    }
    assert response.headers["cache-control"] == "max-age=3600"


def test_alerts_near_a_click_use_the_tile_filters(client):
    query = "lat=-12.30001&lng=22.30001&z=10&start_date=2026-11-01&end_date=2026-11-16"

    all_alerts = client.get(f"{PREFIX}/alerts?{query}").json()["data"]
    high = client.get(f"{PREFIX}/alerts?{query}&high_confidence_only=true").json()[
        "data"
    ]

    assert all_alerts["count"] == 2
    assert [a["alert__date"] for a in all_alerts["alerts"]] == [
        "2026-11-16",
        "2026-11-10",
    ]
    assert high == {
        "count": 1,
        "alerts": [
            {
                "latitude": -12.30001,
                "longitude": 22.30001,
                "alert__date": "2026-11-16",
                "alert__time_utc": "0130",
                "confidence__cat": "h",
            }
        ],
    }


def test_unavailable_points_return_503(tmp_path, monkeypatch):
    monkeypatch.setattr(
        route,
        "_store",
        PointsStore(FixedAlerts(None), str(tmp_path / "cache")),
    )
    app = FastAPI()
    app.include_router(route.router)

    response = TestClient(app).get(f"{TILES}/{TILE}.png")

    assert response.status_code == 503


class SlowAlerts(FixedAlerts):
    """Alerts whose read waits for `gate`."""

    def __init__(self, alerts):
        super().__init__(alerts)
        self.gate = threading.Event()

    def read(self, version):
        assert self.gate.wait(30)
        return super().read(version)


def test_requests_during_the_first_load_get_503_at_once(tmp_path, monkeypatch):
    source = SlowAlerts(ALERTS)
    store = PointsStore(source, str(tmp_path / "cache"))
    monkeypatch.setattr(route, "_store", store)
    app = FastAPI()
    app.include_router(route.router)
    client = TestClient(app)

    start = time.monotonic()
    loading = client.get(f"{PREFIX}/default_date_range")
    waited = time.monotonic() - start
    source.gate.set()
    store.current(wait=True)

    assert loading.status_code == 503 and waited < 5
    assert client.get(f"{PREFIX}/default_date_range").status_code == 200


def test_503s_are_logged_once_a_minute_with_a_count(caplog):
    now = [0.0]
    log = route.UnavailableLog(60, clock=lambda: now[0])

    with caplog.at_level(logging.WARNING, logger="fastapi"):
        log.note("still loading")  # the first is logged at once
        log.note("still loading")
        now[0] = 30
        log.note("still loading")
        now[0] = 61
        log.note("still loading")

    messages = [r.getMessage() for r in caplog.records]
    assert messages == [
        "Answered 1 VIIRS datashader request(s) with 503: still loading",
        "Answered 3 VIIRS datashader request(s) with 503: still loading",
    ]


def test_routes_are_left_out_of_the_api_docs(client):
    paths = client.get("/openapi.json").json()["paths"]

    assert not [path for path in paths if "datashader" in path]
    assert client.get(f"{PREFIX}/default_date_range").status_code == 200
