"""NASA VIIRS fire alerts as raster tiles rendered with datashader from the
last year of alerts in the zeno VIIRS Iceberg table, held in memory (see
app/utils/viirs_points.py).

The tiles are under .../dynamic/ so that CloudFront's "*/dynamic/*" behavior
sends them to this app with their query strings; its "*.png" behavior would
send them to the static tile bucket and drop the dates. The prefix avoids
/latest/, which CloudFront redirects to the Data API's latest version.

These routes are experimental, so they are left out of the API docs.
"""

import threading
import time
from datetime import date, timedelta
from typing import List, Optional, Tuple

import pendulum
from fastapi import APIRouter, HTTPException, Path, Query, Response
from fastapi.logger import logger
from fastapi.responses import ORJSONResponse
from pydantic import BaseModel

from ...settings.globals import GLOBALS
from ...utils.viirs_points import (
    IcebergAlerts,
    NotReady,
    Points,
    PointsStore,
    nearby_alerts,
    render_tile,
    s3_tables_catalog,
)
from .. import DATE_REGEX, validate_dates

router = APIRouter(include_in_schema=False)

PREFIX = "/nasa_viirs_fire_alerts/datashader"
CACHE_CONTROL = "max-age=3600"
DEFAULT_DAYS = 30
TILE_Y_REGEX = r"^\d+(@2x)?$"

_store: Optional[PointsStore] = None
_store_lock = threading.Lock()


def store() -> PointsStore:
    global _store
    with _store_lock:
        if _store is None:
            if not GLOBALS.viirs_alerts_warehouse:
                raise ValueError("VIIRS_ALERTS_WAREHOUSE is not set")
            _store = PointsStore(
                IcebergAlerts(
                    s3_tables_catalog(GLOBALS.viirs_alerts_warehouse),
                    GLOBALS.viirs_alerts_table,
                    GLOBALS.viirs_alerts_days,
                ),
                GLOBALS.viirs_points_cache_dir,
                GLOBALS.viirs_points_refresh_seconds,
            )
        return _store


def warm_up() -> None:
    """Load the points in the background, so datashader tile requests needn't wait for
    them (they get 503s until then)."""
    started = time.monotonic()

    def load():
        while True:
            try:
                points = store().current(wait=True)
                break
            except Exception:
                # the store logs the failure and retries; wait for that
                if _store is None:  # it couldn't even be set up
                    logger.exception("VIIRS datashader tiles are unavailable")
                    return
        # compile datashader's numba code before the first real request
        end = date.fromisoformat(points.max_alert_date)
        for high_confidence_only in (False, True):
            render_tile(
                points, 0, 0, 0, end - timedelta(days=6), end, high_confidence_only
            )
        # each machine's converting process speaks for the machine
        log = logger.info if store().built_here else logger.debug
        log(
            "VIIRS datashader tiles ready %ss after startup, alerts up to %s"
            % (round(time.monotonic() - started), points.max_alert_date)
        )

    threading.Thread(target=load, daemon=True).start()


class UnavailableLog:
    """Logs requests answered with 503 at most once a minute, with a count,
    rather than once each."""

    def __init__(self, seconds: float = 60, clock=time.monotonic):
        self.seconds = seconds
        self.clock = clock
        self.count = 0
        self.logged_at: Optional[float] = None
        self.lock = threading.Lock()

    def note(self, reason: str) -> None:
        with self.lock:
            self.count += 1
            now = self.clock()
            if self.logged_at is not None and now - self.logged_at < self.seconds:
                return
            count, self.count, self.logged_at = self.count, 0, now
        logger.warning(
            "Answered %s VIIRS datashader request(s) with 503: %s" % (count, reason)
        )


_unavailable_log = UnavailableLog()


def current_points() -> Points:
    try:
        return store().current()
    except Exception as error:
        reason = str(error) if isinstance(error, NotReady) else repr(error)
        _unavailable_log.note(reason)
        raise HTTPException(status_code=503, detail="VIIRS alerts not available yet")


def date_range(
    points: Points,
    start_date: Optional[str],
    end_date: Optional[str],
    force_date_range: bool,
) -> Tuple[date, date]:
    """The requested dates, defaulting to the 30 days ending on the last
    complete day, checked like the dynamic VIIRS vector tiles' dates."""
    # The pipeline appends once a day, a few hours into the UTC day, and the
    # Iceberg table keeps that partial day until the next append completes it.
    last_complete_day = date.fromisoformat(points.max_alert_date) - timedelta(days=1)
    end = end_date or last_complete_day.isoformat()
    start = (
        start_date
        or (date.fromisoformat(end) - timedelta(days=DEFAULT_DAYS - 1)).isoformat()
    )
    validate_dates(start, end, force_date_range)
    return (
        pendulum.from_format(start, "YYYY-MM-DD").date(),
        pendulum.from_format(end, "YYYY-MM-DD").date(),
    )


START_DATE = Query(
    None,
    pattern=DATE_REGEX,
    description="Only show alerts for given date and after. Defaults to 29 days "
    "before the end date.",
)
END_DATE = Query(
    None,
    pattern=DATE_REGEX,
    description="Only show alerts until given date. Defaults to the day before the "
    "newest alert date, the last complete day.",
)
FORCE_DATE_RANGE = Query(
    False,
    description="Bypass the built-in limitation to query more than 90 days at a "
    "time. Use cautiously!",
)
HIGH_CONFIDENCE_ONLY = Query(False, title="Only show high confidence alerts")


class DateRange(BaseModel):
    start_date: date
    end_date: date


class DateRangeResponse(BaseModel):
    data: DateRange
    status: str = "success"


@router.get(
    f"{PREFIX}/default_date_range",
    response_class=ORJSONResponse,
    response_model=DateRangeResponse,
    response_description="Date range the datashader VIIRS tiles show when no "
    "start or end date is specified",
    tags=["Raster Tiles"],
)
def viirs_datashader_default_date_range(response: Response) -> DateRangeResponse:
    """Date range the datashader VIIRS fire alert tiles show when no start or
    end date is specified, for labelling a map of them."""
    start, end = date_range(current_points(), None, None, False)
    response.headers["Cache-Control"] = CACHE_CONTROL
    return DateRangeResponse(data=DateRange(start_date=start, end_date=end))


class Alert(BaseModel):
    latitude: float
    longitude: float
    alert__date: date
    alert__time_utc: str
    confidence__cat: str


class NearbyAlerts(BaseModel):
    count: int
    alerts: List[Alert]


class NearbyAlertsResponse(BaseModel):
    data: NearbyAlerts
    status: str = "success"


@router.get(
    f"{PREFIX}/alerts",
    response_class=ORJSONResponse,
    response_model=NearbyAlertsResponse,
    response_description="Alerts near a point, newest first",
    tags=["Raster Tiles"],
)
def viirs_datashader_alerts(
    response: Response,
    lat: float = Query(
        ..., ge=-85.0511, le=85.0511, description="Latitude of the click"
    ),
    lng: float = Query(..., ge=-180, le=180, description="Longitude of the click"),
    z: int = Query(..., ge=0, le=22, description="Zoom level of the tiles shown"),
    start_date: Optional[str] = START_DATE,
    end_date: Optional[str] = END_DATE,
    force_date_range: bool = FORCE_DATE_RANGE,
    high_confidence_only: bool = HIGH_CONFIDENCE_ONLY,
    limit: int = Query(20, ge=1, le=100, description="Most alerts to return"),
) -> NearbyAlertsResponse:
    """The alerts drawn within a few pixels of a clicked point on the
    datashader VIIRS tiles, with the same dates and confidence as the tiles,
    newest first. `count` is the total; at most `limit` alerts are listed."""
    points = current_points()
    start, end = date_range(points, start_date, end_date, force_date_range)
    count, alerts = nearby_alerts(
        points, lng, lat, z, start, end, high_confidence_only, limit=limit
    )
    response.headers["Cache-Control"] = CACHE_CONTROL
    return NearbyAlertsResponse(data=NearbyAlerts(count=count, alerts=alerts))


@router.get(
    f"{PREFIX}/dynamic/{{z}}/{{x}}/{{y}}.png",
    response_class=Response,
    tags=["Raster Tiles"],
    response_description="PNG Raster Tile",
)
def viirs_datashader_tile(
    z: int = Path(..., ge=0, le=22, description="Zoom level"),
    x: int = Path(..., ge=0, description="Tile grid column"),
    y: str = Path(
        ...,
        pattern=TILE_Y_REGEX,
        description="Tile grid row, optionally with @2x for 512-pixel tiles",
    ),
    start_date: Optional[str] = START_DATE,
    end_date: Optional[str] = END_DATE,
    force_date_range: bool = FORCE_DATE_RANGE,
    high_confidence_only: bool = HIGH_CONFIDENCE_ONLY,
) -> Response:
    """NASA VIIRS fire alerts as 256-pixel PNG tiles
    (512 with @2x), styled like the dynamic VIIRS vector tiles: nearby alerts
    are counted together, and dots range from orange (few alerts) to black
    (16 or more). Any period of up to 90 days in the data can be shown;
    by default, the 30 days ending on the last complete day are shown."""
    row, _, scale = y.partition("@")
    tile_y = int(row)
    if x >= 2**z or tile_y >= 2**z:
        raise HTTPException(status_code=400, detail="Tile index is out of bounds")
    points = current_points()
    start, end = date_range(points, start_date, end_date, force_date_range)
    png = render_tile(
        points,
        z,
        x,
        tile_y,
        start,
        end,
        high_confidence_only,
        scale=2 if scale else 1,
    )
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": CACHE_CONTROL},
    )
