// Pure functions, kept apart from the hardware so they can be tested on a PC.
#pragma once
#include <stdint.h>
#include <stdio.h>

// ADXL355 FIFO entry: a 20-bit signed value, left-justified in 3 bytes. Bit 1
// is set when the FIFO was empty, bit 0 marks the X axis.
inline int32_t adxlValue(const uint8_t *b) {
  uint32_t raw = ((uint32_t)b[0] << 16) | ((uint32_t)b[1] << 8) | b[2];
  int32_t v = (int32_t)(raw >> 4);
  return (v & 0x80000) ? v - 0x100000 : v;
}
inline bool adxlEmpty(const uint8_t *b) { return b[2] & 0x02; }
inline bool adxlIsX(const uint8_t *b) { return b[2] & 0x01; }

// {'ENZ', 1507760140.530, 614, 916}. Returns the length, or 0 if it did not fit.
inline size_t formatPacket(char *out, size_t size, const char *channel, int64_t startMs,
                           const int32_t *samples, int count) {
  int used = snprintf(out, size, "{'%s', %lld.%03d", channel,
                      (long long)(startMs / 1000), (int)(startMs % 1000));
  for (int i = 0; i < count && used > 0 && (size_t)used < size; i++)
    used += snprintf(out + used, size - used, ", %ld", (long)samples[i]);
  if (used <= 0 || (size_t)used + 2 > size) return 0;
  out[used++] = '}';
  out[used] = 0;
  return used;
}
