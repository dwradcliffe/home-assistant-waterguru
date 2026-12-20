"""Tests for parsing WaterGuru API data into devices."""

from __future__ import annotations

import logging

import pytest

from custom_components.waterguru import waterguru_device
from custom_components.waterguru.waterguru_device import (
    WaterGuruDevice,
    _parse_days_remaining,
)

from .conftest import load_dashboard


@pytest.fixture(autouse=True)
def clear_warned_texts():
    """Reset the dedupe cache for unrecognized time-left warnings."""
    waterguru_device._unrecognized_time_left_texts.clear()
    yield
    waterguru_device._unrecognized_time_left_texts.clear()


@pytest.fixture
def water_body() -> dict:
    """Return the first water body from the fixture."""
    return load_dashboard()["waterBodies"][0]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12 days left", 12),
        ("1 day left", 1),
        ("0 days left", 0),
        ("7 weeks left", 49),
        ("1 week left", 7),
        ("5 months left", 150),
        ("1 Month left", 30),
        ("  3 DAYS", 3),
        ("-2 days left", -2),
        ("-1 week", -7),
    ],
)
def test_parse_days_remaining(text: str, expected: int) -> None:
    """Recognized time-left formats are converted to days."""
    assert _parse_days_remaining(text) == expected


@pytest.mark.parametrize(
    "text", ["Unknown", "", "days left", "about 3 days", "3 years left", None, 5]
)
def test_parse_days_remaining_unrecognized(
    text, caplog: pytest.LogCaptureFixture
) -> None:
    """Unrecognized formats return None and log a warning."""
    with caplog.at_level(logging.WARNING):
        assert _parse_days_remaining(text) is None
    assert "Unrecognized cassette timeLeftText" in caplog.text


def test_parse_days_remaining_warns_once(caplog: pytest.LogCaptureFixture) -> None:
    """The same unrecognized text only logs once."""
    with caplog.at_level(logging.WARNING):
        _parse_days_remaining("Soon")
        _parse_days_remaining("Soon")
    assert caplog.text.count("Unrecognized cassette timeLeftText") == 1


def test_device_properties(water_body: dict) -> None:
    """Device exposes the expected fields from the water body payload."""
    device = WaterGuruDevice(water_body)

    assert device.device_id == "wb-1"
    assert device.name == "WaterGuru Backyard Pool"
    assert device.product_name == "SENSE S2"
    assert device.serial_number == "12345"
    assert device.firmware_version == "2.1.0"
    assert device.status == "YELLOW"
    assert device.last_measurement_time == "2026-12-19T14:30:00Z"
    assert device.cassette_time_left_text == "7 weeks left"
    assert device.sensors == {
        "temp": 78.5,
        "rssi": -62,
        "battery": 85,
        "cassette": 40,
        "cassette_days_remaining": 49,
    }
    assert set(device.measurements) == {"FREE_CL", "PH", "SKIMMER_FLOW"}
    assert device.measurements["PH"]["floatValue"] == 7.4


def test_device_minimal_payload() -> None:
    """Optional fields are absent rather than raising."""
    device = WaterGuruDevice(
        {
            "waterBodyId": "wb-2",
            "name": "Spa",
            "status": "GREEN",
            "pods": [{"pod": {"podId": 1, "product": "SENSE"}}],
        }
    )

    assert device.firmware_version is None
    assert device.last_measurement_time is None
    assert device.cassette_time_left_text is None
    assert device.measurements == {}
    assert device.sensors == {"temp": None, "rssi": None}


def test_device_cassette_without_time_left_text(water_body: dict) -> None:
    """A LAB refillable without timeLeftText has no days-remaining sensor."""
    water_body["pods"][0]["refillables"] = [{"type": "LAB", "pctLeft": 10}]
    device = WaterGuruDevice(water_body)

    assert device.sensors["cassette"] == 10
    assert "cassette_days_remaining" not in device.sensors
    assert device.cassette_time_left_text is None


def test_device_unrecognized_time_left_text(water_body: dict) -> None:
    """An unparseable timeLeftText keeps the raw text but reports unknown days."""
    water_body["pods"][0]["refillables"] = [
        {"type": "LAB", "pctLeft": 10, "timeLeftText": "Unknown"}
    ]
    device = WaterGuruDevice(water_body)

    assert device.sensors["cassette_days_remaining"] is None
    assert device.cassette_time_left_text == "Unknown"


def test_device_diagnostics(water_body: dict) -> None:
    """Diagnostics include parsed data and the raw payload."""
    device = WaterGuruDevice(water_body)
    diag = device.diagnostics

    assert diag["name"] == "WaterGuru Backyard Pool"
    assert diag["standard_sensors"] == device.sensors
    assert diag["measurements"] == device.measurements
    assert diag["raw_data"] is water_body
