# SPDX-License-Identifier: Apache-2.0 OR MIT
"""USB transport to an Amlogic SoC in USB boot mode, and amlusb's errors."""

import errno
import logging
import time

import usb.core
import usb.util

log = logging.getLogger(__name__)

VENDOR_ID = 0x1B8E

_OUT = 0x40  # vendor request, host to device
_IN = 0xC0  # vendor request, device to host


class Error(Exception):
    """Base of every amlusb error."""


class NotFound(Error):
    pass


class PermissionDenied(Error):
    pass


class Timeout(Error):
    pass


class ProtocolError(Error):
    pass


def _usb_call(fn, *args):
    try:
        return fn(*args)
    except usb.core.USBTimeoutError as e:
        raise Timeout(str(e)) from e
    except usb.core.USBError as e:
        if e.errno == errno.EACCES:
            raise PermissionDenied(f"{e} (check the udev rule for {VENDOR_ID:04x})") from e
        raise ProtocolError(str(e)) from e


def _path(dev) -> str:
    return f"{dev.bus}-{'.'.join(map(str, dev.port_numbers or ()))}"


class Transport:
    """Vendor control requests and bulk transfers to one device, each bounded by `timeout` s."""

    def __init__(self, dev, ep_out, ep_in, timeout: float = 10.0):
        self._dev = dev
        self._ep_out = ep_out
        self._ep_in = ep_in
        self.timeout = timeout

    @classmethod
    def open(cls, path: str | None = None, timeout: float = 10.0):
        """Open the device at bus-port `path` (e.g. "1-3"), waiting up to `timeout` s for it.

        Without a path there must be exactly one device.
        """
        deadline = time.monotonic() + timeout
        while True:
            try:
                found = list(usb.core.find(find_all=True, idVendor=VENDOR_ID))
            except usb.core.NoBackendError as e:
                raise Error("libusb not found") from e
            if path is not None:
                found = [d for d in found if _path(d) == path]
            if len(found) > 1:
                raise NotFound(f"several devices, pick one: {', '.join(map(_path, found))}")
            if found or time.monotonic() > deadline:
                break
            time.sleep(0.1)
        if not found:
            raise NotFound(f"no {VENDOR_ID:04x} device" + (f" at {path}" if path else ""))
        dev = found[0]
        cfg = _usb_call(dev.get_active_configuration)
        intf = cfg[(0, 0)]

        def endpoint(direction):
            return usb.util.find_descriptor(
                intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == direction
            )

        return cls(dev, endpoint(usb.util.ENDPOINT_OUT), endpoint(usb.util.ENDPOINT_IN), timeout)

    @property
    def path(self) -> str:
        return _path(self._dev)

    @property
    def _ms(self) -> int:
        return int(self.timeout * 1000)

    def ctrl_out(self, req: int, value: int, index: int, data: bytes | None = None) -> None:
        log.debug("ctrl out %#04x %#06x %#06x %s", req, value, index, data.hex() if data else "")
        _usb_call(self._dev.ctrl_transfer, _OUT, req, value, index, data, self._ms)

    def ctrl_in(self, req: int, value: int, index: int, length: int) -> bytes:
        data = bytes(_usb_call(self._dev.ctrl_transfer, _IN, req, value, index, length, self._ms))
        log.debug("ctrl in  %#04x %#06x %#06x %s", req, value, index, data.hex())
        return data

    def bulk_out(self, data: bytes) -> None:
        # pyusb returns the count, short, when the transfer times out part way
        sent = _usb_call(self._ep_out.write, data, self._ms)
        if sent != len(data):
            raise Timeout(f"bulk write: {sent} of {len(data)} bytes sent")

    def bulk_in(self, length: int) -> bytes:
        return bytes(_usb_call(self._ep_in.read, length, self._ms))
