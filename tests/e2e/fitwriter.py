"""
Minimal FIT file writer for test fixtures (activity files with record messages).

Writes only what workout_overlay reads: file_id, record (timestamp, position,
speed, distance, altitude, heart rate, temperature, dive fields) and an optional
session sport. Values use the FIT profile scales/offsets, so fitparse decodes
them back to the same physical units.
"""

import struct
from datetime import datetime, timezone

FIT_EPOCH = datetime(1989, 12, 31, tzinfo=timezone.utc)

# base type ids
UINT8, SINT8, UINT16, SINT16, UINT32, SINT32, ENUM = 0x02, 0x01, 0x84, 0x83, 0x86, 0x85, 0x00
_FMT = {UINT8: "B", SINT8: "b", UINT16: "H", SINT16: "h", UINT32: "I", SINT32: "i", ENUM: "B"}
_INVALID = {UINT8: 0xFF, SINT8: 0x7F, UINT16: 0xFFFF, SINT16: 0x7FFF,
            UINT32: 0xFFFFFFFF, SINT32: 0x7FFFFFFF, ENUM: 0xFF}

# record (global 20) fields: name -> (field num, base type, scale, offset)
RECORD_FIELDS = {
    "timestamp": (253, UINT32, 1, 0),
    "position_lat": (0, SINT32, 1, 0),        # semicircles (raw)
    "position_long": (1, SINT32, 1, 0),
    "altitude": (2, UINT16, 5, 500),
    "heart_rate": (3, UINT8, 1, 0),
    "distance": (5, UINT32, 100, 0),
    "speed": (6, UINT16, 1000, 0),
    "temperature": (13, SINT8, 1, 0),
    "enhanced_speed": (73, UINT32, 1000, 0),
    "enhanced_altitude": (78, UINT32, 5, 500),
    "depth": (92, UINT32, 1000, 0),
    "time_to_surface": (95, UINT32, 1, 0),
    "ndl_time": (96, UINT32, 1, 0),
    "cns_load": (97, UINT8, 1, 0),
}

_CRC_TABLE = [0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
              0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400]


def _crc(data, crc=0):
    for byte in data:
        tmp = _CRC_TABLE[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _CRC_TABLE[byte & 0xF]
        tmp = _CRC_TABLE[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _CRC_TABLE[(byte >> 4) & 0xF]
    return crc


def _fit_ts(dt):
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int((dt - FIT_EPOCH).total_seconds())


def _encode(value, base, scale, offset):
    if value is None:
        return _INVALID[base]
    if isinstance(value, datetime):
        return _fit_ts(value)
    return int(round((float(value) + offset) * scale))


def _definition(local, global_num, fields):
    out = struct.pack("<BBBHB", 0x40 | local, 0, 0, global_num, len(fields))
    for num, base in fields:
        out += struct.pack("<BBB", num, struct.calcsize(_FMT[base]), base)
    return out


def _data(local, fields, values):
    return struct.pack("<B", local) + b"".join(
        struct.pack("<" + _FMT[base], v) for (_num, base), v in zip(fields, values))


def write_fit(path, records, sport=None, sub_sport=None):
    """records: list of dicts keyed by RECORD_FIELDS names (naive datetimes = UTC).
    sport/sub_sport: optional FIT enum ints for a session message (e.g. 53 = diving)."""
    body = b""
    # file_id: type=activity(4), manufacturer=development(255), product=0, time_created
    fid = [(0, ENUM), (1, UINT16), (2, UINT16), (4, UINT32)]
    body += _definition(0, 0, fid)
    body += _data(0, fid, [4, 255, 0, _fit_ts(records[0]["timestamp"])])

    names = [n for n in RECORD_FIELDS if any(r.get(n) is not None for r in records)]
    rfields = [(RECORD_FIELDS[n][0], RECORD_FIELDS[n][1]) for n in names]
    body += _definition(1, 20, rfields)
    for r in records:
        vals = [_encode(r.get(n), RECORD_FIELDS[n][1], RECORD_FIELDS[n][2], RECORD_FIELDS[n][3])
                for n in names]
        body += _data(1, rfields, vals)

    if sport is not None:
        sfields = [(253, UINT32), (5, ENUM), (6, ENUM)]
        body += _definition(2, 18, sfields)
        body += _data(2, sfields, [_fit_ts(records[-1]["timestamp"]), sport,
                                   sub_sport if sub_sport is not None else 0])

    header = struct.pack("<BBHI4s", 14, 0x10, 2093, len(body), b".FIT")
    header += struct.pack("<H", _crc(header))
    data = header + body
    with open(path, "wb") as f:
        f.write(data + struct.pack("<H", _crc(data)))
