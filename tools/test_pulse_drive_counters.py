#!/usr/bin/env python3
"""Host unit test for PulseDriveCounters.h (bit-sliced 4-bit pulse budgets,
disjoint black/white masks, retargeting, failed-transfer safety, and HOLD ending)."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INCLUDE_DIR = ROOT / "libs" / "display" / "FreeInkDisplay" / "include"

TEST_CPP = r"""
#include <PulseDriveCounters.h>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>

int main() {
  constexpr size_t kBytes = 16;  // 128 pixels (4 uint32_t words)
  freeink::PulseDriveCounters<kBytes> counters;

  uint8_t clean[kBytes];
  uint8_t target[kBytes];
  uint8_t black[kBytes];
  uint8_t white[kBytes];

  // Start clean white (0xFF).
  std::memset(clean, 0xFF, sizeof(clean));
  counters.seed(clean);
  assert(counters.pendingPixels() == 0);
  assert(!counters.needsHoldEnding());

  // 1. Flip byte 0 to 0x00 (8 black pixels) with blackPulses=3, whitePulses=2.
  std::memcpy(target, clean, sizeof(target));
  target[0] = 0x00;
  uint32_t pending = counters.prepare(target, 3, 2, black, white);
  assert(pending == 8);
  assert(black[0] == 0xFF && white[0] == 0x00);
  for (size_t i = 0; i < kBytes; ++i) assert((black[i] & white[i]) == 0);

  // Failed transfer safety: calling prepare again without complete() does NOT lose budget.
  pending = counters.prepare(target, 3, 2, black, white);
  assert(pending == 8);

  // Deliver 2 scans -> still 1 pulse left on those 8 pixels.
  counters.complete(black, white);
  assert(counters.pendingPixels() == 8);
  counters.complete(black, white);
  assert(counters.pendingPixels() == 8);

  // 2. Retarget 4 of those 8 pixels back to white mid-flight (0x0F -> bits 0..3 white, 4..7 black).
  target[0] = 0x0F;
  pending = counters.prepare(target, 3, 2, black, white);
  assert(pending == 8);
  assert(black[0] == 0xF0);  // remaining 4 black pixels still have 1 pulse left
  assert(white[0] == 0x0F);  // retargeted 4 white pixels restarted with whitePulses=2

  // Deliver 1 scan -> black 4 finish (0 left), white 4 have 1 left!
  counters.complete(black, white);
  assert(counters.pendingPixels() == 4);
  pending = counters.prepare(target, 3, 2, black, white);
  assert(pending == 4);
  assert(black[0] == 0x00);
  assert(white[0] == 0x0F);

  // Deliver final white scan -> all 0 left, HOLD ending now owed!
  counters.complete(black, white);
  assert(counters.pendingPixels() == 0);
  assert(counters.needsHoldEnding());

  // Calling complete() on an already-zero counter must NOT underflow 0 -> 15.
  counters.complete(black, white);
  assert(counters.pendingPixels() == 0);

  counters.markHoldEndingDelivered();
  assert(!counters.needsHoldEnding());

  // 3. Clamp budgets > 15 to kMaxPulses (15).
  target[1] = 0xFE;  // 1 pixel black
  pending = counters.prepare(target, 99, 99, black, white);
  assert(pending == 1);
  for (int step = 0; step < 15; ++step) {
    assert(counters.pendingPixels() == 1);
    counters.complete(black, white);
  }
  assert(counters.pendingPixels() == 0);
  assert(counters.needsHoldEnding());

  std::puts("PulseDriveCounters host C++ tests PASSED");
  return 0;
}
"""


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "test_pulse.cpp"
        exe = Path(td) / "test_pulse"
        src.write_text(TEST_CPP, encoding="utf-8")
        subprocess.run(
            ["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{INCLUDE_DIR}", str(src), "-o", str(exe)],
            check=True,
        )
        subprocess.run([str(exe)], check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
