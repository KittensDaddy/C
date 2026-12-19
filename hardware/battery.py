# -*- coding: utf-8 -*-
"""Waveshare UPS HAT (C) battery monitor (INA219) with graceful fallback.

The UPS HAT (C) exposes an INA219 on I2C bus 1 (default address 0x43). We talk
to it directly through smbus2 instead of the pip-only INA219 helper library, so
the headless Pi needs only the distro python3-smbus2 package.

INA219 registers are big-endian; smbus2.read_word_data returns the two bytes
little-endian, so words are byte-swapped. Shunt resistor on UPS HAT (C) is
0.1 ohm: shunt voltage LSB is 10 uV -> 0.1 mA per count.
"""
import time
import sys
import os
import logging

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402


def _swap16(value):
    return ((value & 0xff) << 8) | ((value >> 8) & 0xff)


class SMBusINA219:
    """Minimal INA219 reader for Waveshare UPS HAT (C) using smbus2."""
    SHUNT_OHMS = 0.1
    REG_SHUNT = 0x01
    REG_BUS = 0x02

    def __init__(self, bus, address):
        self._bus = bus
        self._address = address

    def _read_u16(self, register):
        raw = self._bus.read_word_data(self._address, register)
        return _swap16(raw & 0xffff)

    def getBusVoltage_V(self):
        # Bus-voltage register: bits 15..3 are the reading, 4 mV per LSB.
        return (self._read_u16(self.REG_BUS) >> 3) * 0.004

    def getCurrent_mA(self):
        raw = self._read_u16(self.REG_SHUNT)
        if raw & 0x8000:
            raw -= 0x10000
        # 10 uV/LSB across 0.1 ohm => 0.1 mA/LSB. Positive = charging.
        return raw * 10.0 / self.SHUNT_OHMS / 1000.0


class Battery:
    def __init__(self):
        self.ina = None
        self.available = False
        self.voltage = None
        self.percent = None
        self._last_read = 0.0        # cache: I2C read is polled per frame
        self._last_vstr = "-.-V"
        self.charging = False        # current flowing into the battery
        self.current_ma = 0.0
        self._init()

    def _init(self):
        last_err = None
        try:
            from smbus2 import SMBus
            bus = SMBus(config.INA219_BUS)
        except Exception as exc:  # noqa: BLE001
            bus = None
            last_err = exc
        for probe in config.INA219_ADDRS:
            try:
                if bus is not None:
                    ina = SMBusINA219(bus, probe)
                else:
                    # Fallback for installs that still have the INA219 helper.
                    import INA219
                    ina = INA219.INA219(config.INA219_BUS, probe)
                # force a read to validate the bus responds
                v = ina.getBusVoltage_V()
                self.ina = ina
                self.available = True
                self.voltage = v
                logging.getLogger("wifibox").info(
                    "INA219 found at 0x%02x on bus %d (%.2fV)",
                    probe, config.INA219_BUS, v)
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
                continue
        if not self.available:
            logging.getLogger("wifibox").warning(
                "battery sensor not found on bus %d addrs %s: %s",
                config.INA219_BUS,
                [hex(a) for a in config.INA219_ADDRS], last_err)
            self.voltage = None

    def read(self, max_age=2.0):
        """Update voltage/percent (cached). Returns (percent, voltage_str)."""
        now = time.time()
        if now - self._last_read < max_age:
            return self.percent, self._last_vstr
        self._last_read = now
        if self.ina is not None:
            try:
                v = self.ina.getBusVoltage_V()
                self.voltage = v
                p = (v - 3.0) / 1.2 * 100.0
                self.percent = max(0, min(100, p))
                self._last_vstr = "%.1fV" % v
                try:
                    # Positive current = flowing into the battery = charging.
                    self.current_ma = self.ina.getCurrent_mA()
                    self.charging = self.current_ma > 30
                except Exception:  # noqa: BLE001
                    pass
                return self.percent, self._last_vstr
            except Exception:  # noqa: BLE001
                self.available = False
                self.ina = None
        self.percent = None
        self._last_vstr = "-.-V"
        return None, self._last_vstr


battery = Battery()
