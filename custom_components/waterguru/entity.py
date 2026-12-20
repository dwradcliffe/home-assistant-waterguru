"""Shared entity helpers for WaterGuru."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN
from .waterguru import WaterGuruDevice


def waterguru_device_info(device: WaterGuruDevice) -> DeviceInfo:
    """Return the full device info for a WaterGuru device.

    Every platform must report the same full info: whichever platform sets up
    first creates the device, and its name drives the generated entity IDs.
    """
    return DeviceInfo(
        identifiers={(DOMAIN, device.device_id)},
        name=device.name,
        manufacturer="WaterGuru",
        model=device.product_name,
        serial_number=device.serial_number,
        sw_version=device.firmware_version,
    )
