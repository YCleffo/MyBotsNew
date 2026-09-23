"""Canonical ID generation for MyBots domain objects.

All aggregate/entity primary keys MUST be generated through ``new_id()``.

Implementation: UUID version 7 (time-ordered) per RFC 9562.

Bit layout (128 bits, big-endian):
  Bits   0-47 : Unix timestamp in milliseconds
  Bits  48-51 : Version = 0x7
  Bits  52-63 : rand_a — 12 random bits
  Bits  64-65 : Variant = 0b10 (RFC 4122)
  Bits  66-127 : rand_b — 62 random bits

Properties:
  - Time-ordered: newer IDs sort after older ones (good for B-tree indexes).
  - No external dependency: uses only ``os.urandom`` and ``time.time``.
  - Do NOT use ``uuid.uuid4()`` or ``random``-based generators elsewhere.
"""

from __future__ import annotations

import os
import time
from uuid import UUID


def new_id() -> UUID:
    """Return a new time-ordered UUID version 7."""
    ts_ms = int(time.time() * 1_000) & 0xFFFF_FFFF_FFFF  # 48 bits

    # 10 random bytes → 80 bits; consume 12 (rand_a) + 62 (rand_b) = 74 bits
    rand = os.urandom(10)
    rand_a = ((rand[0] << 4) | (rand[1] >> 4)) & 0xFFF
    rand_b = int.from_bytes(rand[2:10], "big") & 0x3FFF_FFFF_FFFF_FFFF

    int_val = (
        (ts_ms << 80)  # bits 80-127 : timestamp (48 bits)
        | (0x7 << 76)  # bits 76-79  : version = 7
        | (rand_a << 64)  # bits 64-75  : rand_a (12 bits)
        | (0b10 << 62)  # bits 62-63  : variant = 0b10
        | rand_b  # bits  0-61  : rand_b (62 bits)
    )
    return UUID(int=int_val)
