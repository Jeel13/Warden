from datetime import UTC, datetime, timedelta
from app.dashboard.router import window_bounds


def test_windows_are_bucket_aligned():
    now = datetime(2026, 11, 30, 14, 37, 12, tzinfo=UTC)
    assert window_bounds("24h", now) == (datetime(2026, 11, 29, 15, tzinfo=UTC), timedelta(hours=1), 24)
    assert window_bounds("7d", now) == (datetime(2026, 11, 24, tzinfo=UTC), timedelta(days=1), 7)
    assert window_bounds("30d", now)[2] == 30
