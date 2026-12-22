"""The firmware's packet code, compiled for the PC and read back by QuakeWatch."""
import shutil
import subprocess
from pathlib import Path

import pytest

from quakewatch import local

HEADER = Path(__file__).parent.parent / "firmware/adxl355_esp32/packet.h"
PROGRAM = """
#include "packet.h"
int main() {
  uint8_t up[3] = {0x3E, 0x80, 0x01}, down[3] = {0xFF, 0xFF, 0xF0}, none[3] = {0, 0, 2};
  int32_t s[2] = {adxlValue(up), adxlValue(down)};
  char out[80];
  if (!adxlIsX(up) || adxlIsX(down) || !adxlEmpty(none) || adxlEmpty(up)) return 1;
  if (formatPacket(out, 20, "ENZ", 1507760140030LL, s, 2) != 0) return 2;
  if (!formatPacket(out, sizeof out, "ENZ", 1507760140030LL, s, 2)) return 3;
  fputs(out, stdout);
  return 0;
}
"""


@pytest.mark.skipif(not shutil.which("g++"), reason="needs g++")
def test_firmware_packets_are_understood(tmp_path):
    source, program = tmp_path / "t.cpp", tmp_path / "t.exe"
    source.write_text(PROGRAM)
    subprocess.run(["g++", "-Wall", "-I", HEADER.parent, source, "-o", program], check=True)
    out = subprocess.run([program], check=True, capture_output=True).stdout
    name, start, counts = local.parse(out)
    assert (name, start) == ("ENZ", 1507760140.030)
    assert list(counts) == [256000, -1]             # 256000 counts is 1 g
