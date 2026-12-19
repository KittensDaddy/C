Vendored minimal wifit3 engine for the WiFi Box RTL8822BU userspace bridge.

- Upstream: https://github.com/derv82/wifit3 (commit 1b95dac), GNU GPL v2 (see LICENSE-wifit3)
- Included: wifit3 userspace drivers (chips/rtl8822bu_dkms), dot11 parser/WSC crypto,
  models, wlan array/interface/station, device USb backend, WPS registrar/pixie/pins.
- Excluded: Textual/Rich UI, campaign PIN brute-force, tests, unrelated chipsets.
- PyUSB 1.3.1 (usb/) is vendored under its BSD-3-Clause license; it uses the
  system libusb-1.0.so.0 present on Raspberry Pi OS.
- Bridge entry point: tools/wifit3_bridge.py (JSON lines on stdout, logs on stderr).
