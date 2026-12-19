"""Decode the byte escapes used by iw and supplicant text interfaces."""
import re


def decode_ssid(value):
    data = bytearray()
    for token in re.finditer(r'\\x([0-9a-fA-F]{2})|.', value, re.S):
        if token.group(1) is not None:
            data.append(int(token.group(1), 16))
        else:
            data.extend(token.group(0).encode('utf-8'))
    return data.decode('utf-8', errors='replace')
