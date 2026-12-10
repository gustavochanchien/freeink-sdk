#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>

namespace freeink {

// Bit-sliced 4-bit per-pixel pulse drive counters, adapted from PaperBoy and
// kuslota/InkBoy (esp32-ws154 components/epd_fast/drive_counters.c).
//
// Each pixel keeps a 4-bit remaining pulse budget (0..15) across four 1bpp
// planes plus a 1bpp target plane. Processing 32 pixels per uint32_t word keeps
// planning fast on single-core ESP32-C3 while allowing caller-sized viewports
// (e.g., 256x256 = 8 KB/plane) instead of requiring 200+ KB for a full X3 frame.
//
// Pixel polarity convention (matches FreeInk 1bpp framebuffers):
//   bit == 0 -> black pixel
//   bit == 1 -> white pixel
//
// Output masks (disjoint: (outBlack[i] & outWhite[i]) == 0 for every byte):
//   outBlack bit == 1 -> drive pixel toward black on the next 1-frame pulse scan
//   outWhite bit == 1 -> drive pixel toward white on the next 1-frame pulse scan
//   both 0            -> HOLD (0 V)
template <size_t FrameBytes>
class PulseDriveCounters {
  static_assert(FrameBytes > 0 && (FrameBytes % sizeof(uint32_t)) == 0,
                "FrameBytes must be a non-zero multiple of 4 bytes (32 pixels)");

 public:
  static constexpr size_t kFrameBytes = FrameBytes;
  static constexpr size_t kWords = FrameBytes / sizeof(uint32_t);
  static constexpr uint8_t kMaxPulses = 15;

  void seed(const uint8_t* cleanFrame) {
    if (cleanFrame) {
      std::memcpy(_target, cleanFrame, FrameBytes);
    } else {
      std::memset(_target, 0xFF, FrameBytes);
    }
    std::memset(_count, 0, sizeof(_count));
    _pendingPixels = 0;
    _holdEndPending = false;
  }

  // Updates per-pixel budgets for `targetFrame` and emits disjoint 1bpp
  // `outBlackMask` and `outWhiteMask` planes for the next 1-frame pulse scan.
  // Returns the number of active driven pixels in the emitted masks.
  uint32_t prepare(const uint8_t* targetFrame, uint8_t blackPulses, uint8_t whitePulses,
                   uint8_t* outBlackMask, uint8_t* outWhiteMask) {
    if (blackPulses > kMaxPulses) blackPulses = kMaxPulses;
    if (whitePulses > kMaxPulses) whitePulses = kMaxPulses;

    uint32_t pending = 0;
    for (size_t i = 0; i < kWords; ++i) {
      uint32_t next = 0;
      std::memcpy(&next, targetFrame + i * sizeof(uint32_t), sizeof(uint32_t));
      const uint32_t changed = next ^ _target[i];
      uint32_t active = 0;
      for (unsigned plane = 0; plane < 4; ++plane) {
        uint32_t value = _count[plane][i];
        if (changed) {
          const uint32_t budget = ((blackPulses & (1u << plane)) ? ~next : 0u) |
                                  ((whitePulses & (1u << plane)) ? next : 0u);
          value = (value & ~changed) | (budget & changed);
          _count[plane][i] = value;
        }
        active |= value;
      }
      _target[i] = next;
      const uint32_t black = active & ~next;
      const uint32_t white = active & next;
      std::memcpy(outBlackMask + i * sizeof(uint32_t), &black, sizeof(uint32_t));
      std::memcpy(outWhiteMask + i * sizeof(uint32_t), &white, sizeof(uint32_t));
      pending += static_cast<uint32_t>(__builtin_popcount(active));
    }
    _pendingPixels = pending;
    if (pending > 0) {
      _holdEndPending = true;
    }
    return pending;
  }

  // Subtracts 1 from each pixel whose counter is active AND matches the
  // delivered mask. Call only after a physical pulse scan succeeded so failed
  // transfers never consume pulse budgets.
  void complete(const uint8_t* deliveredBlackMask, const uint8_t* deliveredWhiteMask) {
    uint32_t pending = 0;
    for (size_t i = 0; i < kWords; ++i) {
      uint32_t b = 0, w = 0;
      std::memcpy(&b, deliveredBlackMask + i * sizeof(uint32_t), sizeof(uint32_t));
      std::memcpy(&w, deliveredWhiteMask + i * sizeof(uint32_t), sizeof(uint32_t));
      uint32_t active = 0;
      for (unsigned plane = 0; plane < 4; ++plane) active |= _count[plane][i];
      // Guard against wrapping inactive counters from 0 to 15.
      uint32_t borrow = active & ((b & ~_target[i]) | (w & _target[i]));
      active = 0;
      for (unsigned plane = 0; plane < 4; ++plane) {
        const uint32_t oldVal = _count[plane][i];
        _count[plane][i] = oldVal ^ borrow;
        borrow &= ~oldVal;
        active |= _count[plane][i];
      }
      pending += static_cast<uint32_t>(__builtin_popcount(active));
    }
    _pendingPixels = pending;
  }

  uint32_t pendingPixels() const { return _pendingPixels; }
  // True once all pixel budgets have finished and a final all-HOLD scan is owed.
  bool needsHoldEnding() const { return _pendingPixels == 0 && _holdEndPending; }
  void markHoldEndingDelivered() { _holdEndPending = false; }

 private:
  uint32_t _target[kWords] = {};
  uint32_t _count[4][kWords] = {};
  uint32_t _pendingPixels = 0;
  bool _holdEndPending = false;
};

}  // namespace freeink
