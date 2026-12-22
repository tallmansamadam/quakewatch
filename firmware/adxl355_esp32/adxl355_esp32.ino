// ESP32 + ADXL355: sends vertical ground motion to QuakeWatch over Wi-Fi.
// Mount the board flat, so that the chip's Z axis points straight up.
#include <SPI.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <sys/time.h>
#include <time.h>
#include "config.h"
#include "packet.h"

const int BATCH = 20;             // samples per packet: 0.16 s at 125 per second
const float SAMPLE_MS = 8.0;
const uint8_t REG_PART_ID = 0x02, REG_FIFO_ENTRIES = 0x05, REG_FIFO_DATA = 0x11,
              REG_FILTER = 0x28, REG_RANGE = 0x2C, REG_POWER = 0x2D, REG_RESET = 0x2F;

SPISettings bus(4000000, MSBFIRST, SPI_MODE0);
WiFiUDP udp;
int32_t samples[BATCH];
int count = 0, axis = -1;
uint32_t lastSample = 0;

void readRegisters(uint8_t reg, uint8_t *out, int n) {
  SPI.beginTransaction(bus);
  digitalWrite(PIN_CS, LOW);
  SPI.transfer((reg << 1) | 1);
  for (int i = 0; i < n; i++) out[i] = SPI.transfer(0);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
}

void writeRegister(uint8_t reg, uint8_t value) {
  SPI.beginTransaction(bus);
  digitalWrite(PIN_CS, LOW);
  SPI.transfer(reg << 1);
  SPI.transfer(value);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
}

bool startSensor() {
  writeRegister(REG_RESET, 0x52);
  delay(100);
  uint8_t id = 0;
  readRegisters(REG_PART_ID, &id, 1);
  if (id != 0xED) return false;
  writeRegister(REG_RANGE, 0x81);   // +/- 2 g, 256000 counts per g
  writeRegister(REG_FILTER, 0x05);  // 125 samples per second, 31 Hz low-pass
  writeRegister(REG_POWER, 0x00);   // measure
  count = 0;
  axis = -1;
  lastSample = millis();
  return true;
}

void sendBatch() {
  struct timeval tv;
  gettimeofday(&tv, NULL);
  int64_t nowMs = (int64_t)tv.tv_sec * 1000 + tv.tv_usec / 1000;
  static char text[BATCH * 9 + 40];
  size_t n = formatPacket(text, sizeof text, "ENZ", nowMs - (int64_t)(BATCH * SAMPLE_MS),
                          samples, BATCH);
  if (!n || WiFi.status() != WL_CONNECTED) return;
  udp.beginPacket(QUAKEWATCH_IP, QUAKEWATCH_PORT);
  udp.write((const uint8_t *)text, n);
  udp.endPacket();
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_CS, OUTPUT);
  digitalWrite(PIN_CS, HIGH);
  SPI.begin(PIN_SCLK, PIN_MISO, PIN_MOSI, PIN_CS);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);             // power saving would delay packets
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_NAME, WIFI_PASSWORD);
  configTime(0, 0, "pool.ntp.org", "time.nist.gov");
  while (!startSensor()) {
    Serial.println("ADXL355 not found, check the wiring");
    delay(2000);
  }
}

void loop() {
  uint8_t entries = 0;
  readRegisters(REG_FIFO_ENTRIES, &entries, 1);
  for (entries &= 0x7F; entries > 0; entries--) {
    uint8_t b[3];
    readRegisters(REG_FIFO_DATA, b, 3);
    if (adxlEmpty(b)) break;
    if (adxlIsX(b)) axis = 0;
    else if (axis >= 0) axis++;
    if (axis != 2) continue;        // X, Y, Z in turn; keep Z
    lastSample = millis();
    samples[count++] = adxlValue(b);
    if (count == BATCH) {
      sendBatch();
      count = 0;
    }
  }
  if (millis() - lastSample > 2000) {
    Serial.println("ADXL355 stopped, restarting it");
    startSensor();
  }
  delay(5);
}
