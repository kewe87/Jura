"""Constants for the JURA integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

from .core import DOMAIN

__all__ = ["DOMAIN"]

# entry data: manufacturer data of the last complete advertisement (hex),
# the machine model is detected from it
CONF_MANUFACTURER_DATA: Final = "manufacturer_data"

UPDATE_INTERVAL: Final = timedelta(seconds=60)

# raise a repair issue after this many polls in a row in which the machine
# was in range but no adapter or active proxy could connect to it
NO_CONNECTABLE_PATH_ISSUE_AFTER: Final = 3

# When the machine shows up again, connection attempts go on this long. The
# machine and its Bluetooth dongle need a while after power-on before they
# accept a connection.
WAKE_CONNECT_TIMEOUT: Final = 90

# While the model is unknown, ask scanners in "auto" mode for an active scan
# of this length at this interval (the model is only in the scan response).
# The minimum interval Home Assistant accepts is 60 s.
MODEL_SCAN_INTERVAL: Final = 60.0
MODEL_SCAN_DURATION: Final = 30.0

ISSUE_NO_CONNECTABLE_PATH: Final = "no_connectable_path"
