# Your own sensors

Public stations are usually too slow for the places nearest an earthquake: the
waves have to reach several of them, and the data arrives about 5 seconds late.
A sensor in your own building skips both. When a strong P wave passes under it,
QuakeWatch raises an alarm at once, and it does so even without the internet.

## What to expect

Tested on real recordings from low-cost sensors (ADXL355 chips) that Grillo's
[OpenEEW](https://openeew.com) project ran in Mexico and Chile. Each sensor was
scored as if it stood alone in your home. The alarm level is a round number picked
after seeing how several levels did on both groups below, so neither group is an
untouched check. Expect somewhat worse results on new earthquakes.

| Shaking at the sensor | Alarmed, before 2019 | Alarmed, 2019 onward |
|---|---|---|
| Strong (intensity V or more) | 4 of 4 | **17 of 18** |
| Light (IV) | 9 of 11 | 15 of 16 |
| Weak (III) | 25 of 41 | 30 of 49 |
| Barely felt or less | 8 of 150 | 3 of 146 |
| Quiet, no earthquake | 0 in 8.8 h | 0 in 10.0 h |

- **Warning time:** every one of the 21 alarms for strong shaking came before it.
  From 2019 onward that left 1.6 to 16.4 seconds, typically 3. Near a small
  earthquake it is shortest: enough to drop and cover, not to leave a building.
- **The miss** was an M4.9 right at the edge of intensity V.
- **It also alarms for weaker earthquakes.** About 6 in 10 that shake weakly set it
  off. The first second of a P wave cannot tell them apart reliably.
- **Losing 10% of packets** at random cost one more strong case (20 of 22 alarmed).

Few recordings had strong shaking: 22, from 15 earthquakes. Quiet time was only 19
hours, so the rate of false alarms from doors, traffic and footsteps is **not
known**. That is why two sensors are better than one.

Rerun it with `python benchmark/local_sensors.py`. Results are in
`benchmark/local-sensors.jsonl`. The recordings are
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) by Grillo and are
downloaded, not included.

## Option 1: build one

### Parts

About $80 to $90 for one sensor, before shipping and tax. The two board prices are
from US shop listings in December 2026; the rest are estimates.

| Part | What to get | About |
|---|---|---|
| Accelerometer board | Analog Devices EVAL-ADXL355-PMDZ | $50 |
| Wi-Fi board | Espressif ESP32-DevKitC-32E | $10 |
| Jumper wires | 0.1 inch (2.54 mm), female-to-female, 10 to 15 cm, at least 6 | $5 |
| USB cable | USB-A to Micro-USB, able to carry data | $5 |
| USB charger | 5 V, 1 A or more | $8 |
| Case | Plastic, about 10 x 6 x 3 cm; metal blocks Wi-Fi | $6 |

You also need screws or strong double-sided tape to fix the boards in the case and
the case to the building.

Before ordering, look at the shop's photos. The ESP32 board is sold with male or
female pins, and the connector on the accelerometer board is unconfirmed here.
Female-to-female wires fit only if both boards have male pins.

The results above were measured with the ADXL355 chip. Another accelerometer would
need different firmware and its own testing.

### Wiring

Pin numbers are for connector P1 on the EVAL-ADXL355-PMDZ, from
[Analog Devices' pin table](https://analogdevicesinc.github.io/system-level/solutions/reference-designs/adxl355-pmdz/).
Unplug the USB cable while you connect the wires.

| P1 pin | Signal | ESP32 |
|---|---|---|
| 1 | CS | IO5 |
| 2 | MOSI | IO23 |
| 3 | MISO | IO19 |
| 4 | SCLK | IO18 |
| 5 | GND | GND |
| 6 | VDD | 3V3, **never 5V** |

### Setup

1. In `firmware/adxl355_esp32`, copy `config.example.h` to `config.h` and fill in
   your Wi-Fi and the address of the computer that runs QuakeWatch.
2. Open `adxl355_esp32.ino` in the Arduino IDE with ESP32 support installed, and
   upload it.
3. Give the ESP32 a fixed address in your router, then add it to `config.toml`:

        [[sensors]]
        name = "Hallway"
        address = "192.168.1.50"
        rate = 125
        scale = 26105

**This firmware has not run on a real board yet.** Its packet code is tested on a
PC and the sketch passes a compiler check against stand-in libraries. Please report
what happens.

## Option 2: a Raspberry Shake

Under Settings, DATACAST, send the data to your computer's address, port 8888. Then
add a sensor with its address, `rate = 100`, and the channel and scale of your
model. The scale is the overall sensitivity in your station's instrument response.
Use `channel = "ENZ"` for the accelerometer in a 4D. For a geophone use
`channel = "EHZ"` and `kind = "vel"`. This option has not been tested on a real unit.

## Placing it

- Screw or glue it to the lowest floor or a structural wall, with Z pointing up. A
  sensor lying loose will slide or rattle.
- Keep it away from doors, washing machines, and anything people bump into.
- Use two, in different rooms. An alarm then needs both within 5 seconds, so one
  slammed door is not enough. If one goes offline the other takes over alone, and
  the dashboard says so.
- Put the sensors, the router and the computer on battery backup. Power often
  fails early in an earthquake.

## Test the alarm

Add a sensor with `address = "127.0.0.1"`, `rate = 100` and `scale = 200000`, start
`quakewatch live`, turn on the alarm sound, and in a second terminal run
`quakewatch drill`. A simulated M6.5 follows 25 seconds later. **This is treated as
real:** it also calls your webhook, so disconnect anything it controls.

## Limits

- Someone on your network could fake a sensor's packets. Keep the sensors on a
  network you trust, and never open port 8888 to the internet.
- Your computer's firewall must let UDP port 8888 in from your own network.
- After a restart a sensor needs 20 seconds before it can detect anything.
- If the internet is down when QuakeWatch starts, only your own sensors watch until
  you restart it.
- It is experimental. If you feel shaking, do not wait for an alarm.
