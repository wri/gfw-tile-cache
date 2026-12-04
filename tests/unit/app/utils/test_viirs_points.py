import io
import threading
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import mercantile
import numpy as np
import pyarrow as pa
import pytest
from PIL import Image
from pyiceberg.table.snapshots import Operation

from app.utils.viirs_points import (
    COUNT_LUT,
    POINT_COLUMNS,
    IcebergAlerts,
    NotReady,
    PointsStore,
    changed_since,
    dot_kernel,
    dot_radius,
    last_days,
    nearby_alerts,
    render_tile,
    s3_tables_catalog,
)


def rgba(color: str):
    return [int(color[i : i + 2], 16) for i in (1, 3, 5)] + [255]


def alert_table(alerts) -> pa.Table:
    """Alerts, as (lat, lon, date, time, confidence) tuples, as a table."""
    return pa.table(
        {
            "latitude": [float(a[0]) for a in alerts],
            "longitude": [float(a[1]) for a in alerts],
            "acq_date": pa.array([date.fromisoformat(a[2]) for a in alerts]),
            "acq_time": [a[3] for a in alerts],
            "confidence": [a[4] for a in alerts],
        }
    )


class FakeSource(IcebergAlerts):
    """Alerts whose version and content a test changes, instead of an Iceberg
    table's."""

    def __init__(self, versions):
        self.versions = versions  # version -> alert tuples
        self.current = next(iter(versions))
        self.reads = []
        self.fail = False
        self.failures_left = 0  # versions to fail before answering
        self.gate = threading.Event()  # reads wait for it
        self.gate.set()

    def __str__(self):
        return "fake alerts"

    def version(self, loaded):
        if self.failures_left:
            self.failures_left -= 1
            raise ConnectionError("catalog unavailable")
        if self.fail:
            raise ConnectionError("catalog unavailable")
        return self.current

    def read(self, version):
        self.reads.append(version)
        assert self.gate.wait(30)
        return alert_table(self.versions[version])


def publish(alerts) -> FakeSource:
    """A source of fixed alerts, as (lat, lon, date, time, confidence)
    tuples."""
    return FakeSource({"1": alerts})


ALERTS = [
    (-12.30001, 22.30001, "2026-09-02", "1210", "n"),
    (-12.30001, 22.30001, "2026-09-01", "0130", "h"),
    (-12.30002, 22.30002, "2026-09-03", "0005", "l"),
    (10.5, -60.25, "2026-08-15", "1745", "n"),
]


@pytest.fixture
def store(tmp_path) -> PointsStore:
    return PointsStore(publish(ALERTS), str(tmp_path / "cache"))


def decode(png: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(png)).convert("RGBA"))


def pixel_of(lon: float, lat: float, z: int, size: int = 256):
    tile = mercantile.tile(lon, lat, z)
    left, bottom, right, top = mercantile.xy_bounds(tile)
    x, y = mercantile.xy(lon, lat)
    column = int((x - left) / (right - left) * size)
    row = int((top - y) / (top - bottom) * size)
    return tile, row, column


def test_count_colors_follow_gfw_ramp():
    assert COUNT_LUT[0][3] == 0
    assert list(COUNT_LUT[1]) == rgba("#FFCC00")
    assert list(COUNT_LUT[2]) == rgba("#F76000")
    assert list(COUNT_LUT[3]) == [
        round((0xF7 + 0xFF) / 2),
        round((0x60 + 0x00) / 2),
        0,
        255,
    ]
    assert list(COUNT_LUT[16]) == rgba("#000000")


def test_dot_sizes_follow_gfw_zoom_stops():
    # 256-pixel tile zoom z is shown at map zoom z - 1
    assert dot_radius(4) == 0.75
    assert dot_radius(1) == 0.75
    assert dot_radius(13) == 4
    assert dot_radius(20) == 4
    # between stops, GFW's layer interpolates exponentially with base 0.5
    assert dot_radius(5) == pytest.approx(0.75 + 0.25 * 2 / 3)


def test_small_dots_fade_like_maplibre_circles():
    # opacity is smoothstep of the distance inside the edge in device pixels:
    # a 0.75-pixel radius centered on a pixel peaks at smoothstep(0.75)
    assert dot_kernel(4, 1).max() == pytest.approx(0.84375)
    # at twice the pixel density the edge fade is half as wide
    assert 0.84375 < dot_kernel(4, 2).max() < 1
    # larger dots are opaque in the middle
    assert dot_kernel(10, 1).max() == 1


def test_points_are_sorted_by_date_and_time(store):
    points = store.current(wait=True)

    assert list(points.day) == sorted(points.day)
    assert [int(t) for t in points.time] == [1745, 130, 1210, 5]
    assert len(points.high_rows) == 1
    assert points.max_alert_date == "2026-09-03"


def test_tile_dot_is_colored_by_alert_count(store):
    points = store.current(wait=True)
    tile, row, column = pixel_of(22.30001, -12.30001, 10)

    all_alerts = decode(
        render_tile(
            points, tile.z, tile.x, tile.y, date(2026, 9, 1), date(2026, 9, 3), False
        )
    )
    one_day = decode(
        render_tile(
            points, tile.z, tile.x, tile.y, date(2026, 9, 2), date(2026, 9, 2), False
        )
    )

    # the three alerts here share one grid cell
    assert list(all_alerts[row, column]) == list(COUNT_LUT[3])
    assert list(one_day[row, column]) == rgba("#FFCC00")
    assert all_alerts.shape == (256, 256, 4)
    assert (all_alerts[..., 3] > 0).sum() < 100  # just one dot


def test_high_confidence_only_and_dates_filter_the_tile(store):
    points = store.current(wait=True)
    tile, row, column = pixel_of(22.30001, -12.30001, 10)

    high = decode(
        render_tile(
            points, tile.z, tile.x, tile.y, date(2026, 9, 1), date(2026, 9, 3), True
        )
    )
    later = decode(
        render_tile(
            points, tile.z, tile.x, tile.y, date(2026, 9, 4), date(2026, 9, 30), False
        )
    )

    assert list(high[row, column]) == rgba("#FFCC00")
    assert later[..., 3].max() == 0


def test_retina_tiles_are_512_pixels(store):
    points = store.current(wait=True)
    tile, row, column = pixel_of(-60.25, 10.5, 10, size=512)

    image = decode(
        render_tile(
            points,
            tile.z,
            tile.x,
            tile.y,
            date(2026, 8, 1),
            date(2026, 8, 30),
            False,
            scale=2,
        )
    )

    assert image.shape == (512, 512, 4)
    assert list(image[row, column]) == rgba("#FFCC00")


def test_dots_near_a_tile_edge_continue_into_the_next_tile(tmp_path):
    z = 12
    left, bottom, right, top = mercantile.bounds(2000, 1500, z)
    # just inside the tile's east edge
    lon, lat = right - (right - left) * 0.001, (bottom + top) / 2
    store = PointsStore(
        publish([(lat, lon, "2026-09-01", "0100", "n")]),
        str(tmp_path / "cache"),
    )

    east = decode(
        render_tile(
            store.current(wait=True),
            z,
            2001,
            1500,
            date(2026, 9, 1),
            date(2026, 9, 1),
            False,
        )
    )

    assert east[:, 0, 3].max() > 0


def test_nearby_alerts_are_newest_first_with_exact_coordinates(store):
    count, alerts = nearby_alerts(
        store.current(wait=True),
        22.30001,
        -12.30001,
        10,
        date(2026, 9, 1),
        date(2026, 9, 3),
        False,
        limit=2,
    )

    assert count == 3
    assert alerts == [
        {
            "latitude": -12.30002,
            "longitude": 22.30002,
            "alert__date": "2026-09-03",
            "alert__time_utc": "0005",
            "confidence__cat": "l",
        },
        {
            "latitude": -12.30001,
            "longitude": 22.30001,
            "alert__date": "2026-09-02",
            "alert__time_utc": "1210",
            "confidence__cat": "n",
        },
    ]


def test_nearby_alerts_respect_confidence_and_distance(store):
    points = store.current(wait=True)

    high = nearby_alerts(
        points, 22.30001, -12.30001, 10, date(2026, 9, 1), date(2026, 9, 3), True
    )
    far = nearby_alerts(
        points, 23.0, -12.30001, 10, date(2026, 9, 1), date(2026, 9, 3), False
    )

    assert high[0] == 1 and high[1][0]["confidence__cat"] == "h"
    assert far == (0, [])


def test_store_reuses_arrays_converted_by_another_process(tmp_path):
    source = publish(ALERTS)
    PointsStore(source, str(tmp_path / "cache")).current(wait=True)

    points = PointsStore(source, str(tmp_path / "cache")).current(wait=True)

    assert len(points.day) == len(ALERTS)
    assert source.reads == ["1"]  # the second store didn't read the alerts


def test_unknown_confidence_values_fail_the_load(tmp_path):
    source = publish([(1.0, 2.0, "2026-09-01", "0100", "x")])

    with pytest.raises(ValueError, match="Confidence"):
        PointsStore(source, str(tmp_path / "cache")).current(wait=True)


# Loading from Iceberg. pyiceberg's local catalog needs SQLAlchemy 2, which the
# tile cache can't install, so these use stand-ins for its table objects.


def snapshot(snapshot_id, operation, parent=None):
    return SimpleNamespace(
        snapshot_id=snapshot_id,
        parent_snapshot_id=parent,
        summary=SimpleNamespace(operation=operation),
    )


class FakeTable:
    """An Iceberg table stand-in: snapshots, and a scan that returns
    `alerts` and records its arguments."""

    def __init__(self, snapshots, alerts=None):
        self.snapshots = {s.snapshot_id: s for s in snapshots}
        self.current = snapshots[-1] if snapshots else None
        self.alerts = alerts
        self.scans = []

    def current_snapshot(self):
        return self.current

    def snapshot_by_id(self, snapshot_id):
        return self.snapshots.get(snapshot_id)

    def scan(self, **kwargs):
        self.scans.append(kwargs)
        return SimpleNamespace(to_arrow=lambda: self.alerts)


HISTORY = [
    snapshot(1, Operation.APPEND),
    snapshot(2, Operation.APPEND, parent=1),
    snapshot(3, Operation.REPLACE, parent=2),  # compaction
    snapshot(4, Operation.REPLACE, parent=3),
]


def test_compactions_dont_change_the_alerts_version():
    assert changed_since(FakeTable(HISTORY), "2") == "2"


def test_appends_change_the_alerts_version():
    history = HISTORY + [snapshot(5, Operation.APPEND, parent=4)]

    assert changed_since(FakeTable(history), "2") == "5"
    assert changed_since(FakeTable(HISTORY), "1") == "4"


def test_unknown_or_expired_versions_load_the_current_snapshot():
    assert changed_since(FakeTable(HISTORY), None) == "4"
    # snapshot 2 expired: the history no longer reaches the loaded version
    assert changed_since(FakeTable(HISTORY[2:]), "1") == "4"
    with pytest.raises(ValueError, match="no snapshots"):
        changed_since(FakeTable([]), None)


def test_iceberg_alerts_reads_the_last_days_of_a_snapshot():
    today = datetime.now(timezone.utc).date()
    alerts = alert_table(
        [
            (1, 2, (today - timedelta(days=d)).isoformat(), "0100", "n")
            for d in (1, 2, 3, 4, 5)
        ]
    )
    table = FakeTable(HISTORY, alerts)
    loaded = []

    def catalog_loader(name, **properties):
        loaded.append(properties)
        return SimpleNamespace(load_table=lambda name: table)

    source = IcebergAlerts({"type": "rest"}, "alerts.viirs", 3, catalog_loader)

    version = source.version(None)
    result = source.read(version)

    (scan,) = table.scans
    assert scan["snapshot_id"] == 4
    assert scan["selected_fields"] == POINT_COLUMNS
    assert scan["row_filter"].term.name == "acq_date"
    assert sorted(result.column("acq_date").to_pylist()) == [
        today - timedelta(days=d) for d in (3, 2, 1)
    ]
    assert loaded == [{"type": "rest"}]  # the catalog is connected once


def test_last_days_ends_at_the_newest_alert():
    alerts = alert_table(
        [(1, 2, day, "0100", "n") for day in ("2026-09-01", "2026-09-09", "2026-09-10")]
    )

    assert last_days(alerts, 2).column("acq_date").to_pylist() == [
        date(2026, 9, 9),
        date(2026, 9, 10),
    ]


def test_s3_tables_catalog_uses_the_bucket_region():
    properties = s3_tables_catalog("arn:aws:s3tables:eu-west-1:123:bucket/tables")

    assert properties["uri"] == "https://s3tables.eu-west-1.amazonaws.com/iceberg"
    assert properties["rest.signing-region"] == "eu-west-1"
    assert properties["warehouse"] == "arn:aws:s3tables:eu-west-1:123:bucket/tables"


def wait_for(condition, seconds=30):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.02)
    return condition()


def test_store_reloads_new_alerts_after_the_refresh_interval(tmp_path):
    now = [0.0]
    source = FakeSource({"1": ALERTS, "2": ALERTS[:1]})
    store = PointsStore(
        source, str(tmp_path / "cache"), refresh_seconds=60, clock=lambda: now[0]
    )
    first = store.current(wait=True)
    source.current = "2"

    now[0] = 30
    before_due = store.current()
    now[0] = 61
    store.current()  # starts the check, still serving the first alerts

    assert before_due is first
    assert wait_for(lambda: len(store.current().day) == 1)
    assert source.reads == ["1", "2"]
    # only the new version's arrays are kept
    assert len([p for p in (tmp_path / "cache").iterdir() if p.name[0] != "."]) == 1


def test_store_keeps_its_alerts_when_nothing_changed_or_the_check_fails(tmp_path):
    now = [0.0]
    source = FakeSource({"1": ALERTS})
    store = PointsStore(
        source, str(tmp_path / "cache"), refresh_seconds=60, clock=lambda: now[0]
    )
    first = store.current(wait=True)

    now[0] = 61
    store.current()
    assert wait_for(lambda: not store._refreshing)
    source.fail = True
    now[0] = 122
    store.current()
    assert wait_for(lambda: not store._refreshing)

    assert store.current() is first
    assert source.reads == ["1"]


def test_current_points_dont_wait_for_the_first_load(tmp_path):
    source = publish(ALERTS)
    source.gate.clear()
    store = PointsStore(source, str(tmp_path / "cache"))

    with pytest.raises(NotReady, match="still loading"):
        store.current()
    source.gate.set()

    points = store.current(wait=True)
    assert len(points.day) == len(ALERTS)
    assert store.current() is points
    assert store.built_here


def test_a_failed_first_load_is_retried_in_the_background(tmp_path):
    source = publish(ALERTS)
    source.failures_left = 2
    store = PointsStore(source, str(tmp_path / "cache"), retry_seconds=0.01)

    with pytest.raises(ConnectionError):
        store.current(wait=True)
    with pytest.raises(NotReady, match="failed"):
        store.current()

    def loaded():
        try:
            return len(store.current().day) == len(ALERTS)
        except NotReady:
            return False

    assert wait_for(loaded)
    assert source.reads == ["1"]  # read once the version could be found


def test_a_process_using_another_ones_arrays_did_not_build_them(tmp_path):
    source = publish(ALERTS)
    PointsStore(source, str(tmp_path / "cache")).current(wait=True)
    second = PointsStore(source, str(tmp_path / "cache"))
    second.current(wait=True)

    assert not second.built_here


def grid_point_lnglat(z, tile_x, tile_y, row, column):
    """Longitude and latitude of a point of the tile's grid of 512 x 512
    cells, counted from its north-west corner."""
    left, bottom, right, top = mercantile.xy_bounds(tile_x, tile_y, z)
    size = (right - left) / 512
    return mercantile.lnglat(left + column * size, top - row * size)


def cluster_store(tmp_path, z, tile_x, tile_y, edge=False):
    """One grid point with 20 alerts and single alerts at the 24 grid points
    around it, at zoom z, in the middle of a tile or just inside its east
    edge."""
    column = 512 - 3 if edge else 256
    alerts = []
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            lon, lat = grid_point_lnglat(z, tile_x, tile_y, 256 + dr, column + dc)
            for _ in range(20 if (dr, dc) == (0, 0) else 1):
                alerts.append((lat, lon, "2026-09-01", "0100", "n"))
    return PointsStore(publish(alerts), str(tmp_path / "cache"))


def test_a_lone_small_dot_is_partly_transparent(tmp_path):
    z, x, y = 4, 9, 8
    # grid point 201 is the center of pixel 100 of a 256-pixel tile
    lon, lat = grid_point_lnglat(z, x, y, 201, 201)
    store = PointsStore(
        publish([(lat, lon, "2026-09-01", "0100", "n")]),
        str(tmp_path / "cache"),
    )

    image = decode(
        render_tile(
            store.current(wait=True), z, x, y, date(2026, 9, 1), date(2026, 9, 1), False
        )
    )

    assert list(image[100, 100, :3]) == rgba("#FFCC00")[:3]
    assert image[100, 100, 3] == round(0.84375 * 255)
    assert (image[..., 3] > 0).sum() == 1


def test_overlapping_dots_are_blended(tmp_path):
    z, x, y = 9, 300, 200
    store = cluster_store(tmp_path, z, x, y)

    image = decode(
        render_tile(
            store.current(wait=True),
            z,
            x,
            y,
            date(2026, 9, 1),
            date(2026, 9, 1),
            False,
            scale=2,
        )
    )

    # the pixels around the 20-alert grid point mix its black with the
    # yellow of the single alerts around it, and are opaque
    center = image[255:257, 255:257].reshape(-1, 4)
    yellow = np.array(rgba("#FFCC00")[:3])
    assert (center[:, 3] == 255).all()
    assert ((center[:, :3] > 0) & (center[:, :3] < yellow.clip(1))).any(axis=1).all()
    # and nothing is pure black
    drawn = image[..., 3] > 0
    assert not ((image[..., :3] == 0).all(axis=-1) & drawn).any()


def test_a_cluster_across_a_tile_edge_is_drawn_whole(tmp_path):
    z, x, y = 9, 300, 200
    day = date(2026, 9, 1)
    (tmp_path / "middle").mkdir()
    (tmp_path / "edge").mkdir()
    middle = cluster_store(tmp_path / "middle", z, x, y)
    edge = cluster_store(tmp_path / "edge", z, x, y, edge=True)

    whole = decode(
        render_tile(middle.current(wait=True), z, x, y, day, day, False, scale=2)
    )
    west = decode(
        render_tile(edge.current(wait=True), z, x, y, day, day, False, scale=2)
    )
    east = decode(
        render_tile(edge.current(wait=True), z, x + 1, y, day, day, False, scale=2)
    )

    # the dots spilling over the edge are drawn in the next tile, the same
    # as when the cluster is in the middle of a tile
    assert (east[..., 3] > 0).any()
    assert (
        np.concatenate([west[..., 3], east[..., 3]], axis=1).sum()
        == whole[..., 3].sum()
    )
