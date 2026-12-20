"""Const for WaterGuru."""

from enum import StrEnum

DOMAIN = "waterguru"
CASSETTE_ISSUE_PREFIX = "cassette_empty_"

class WaterGuruEntityAttributes(StrEnum):
    """Possible entity attributes."""

    LAST_MEASUREMENT = "last_measurement"
    DESC = "description"
    STATUS_COLOR = "status_color"
    ADVICE = "advice"
    TIME_LEFT_TEXT = "time_left_text"
