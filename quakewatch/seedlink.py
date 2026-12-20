"""A small SeedLink 3 client.

SeedLink is the protocol seismic networks use to stream data. The server sends
520-byte packets: an 8-byte header ("SL" + sequence) and one miniSEED record.
"""
import datetime as dt
import logging
import socket
import struct
import time
import xml.etree.ElementTree as ET

from .fdsn import decode

log = logging.getLogger("quakewatch")


class SeedLinkError(Exception):
    pass


def _line(stream):
    line = stream.readline()
    if not line:
        raise SeedLinkError("server closed the connection")
    return line.decode("ascii", "replace").strip()


def streaming_now(host, port, max_age=300):
    """Channel keys the server has fresh data for.

    Asking matters because servers answer OK to stations they do not carry.
    """
    text = []
    with socket.create_connection((host, port), timeout=30) as sock:
        sock.settimeout(60)
        with sock.makefile("rb") as stream:
            sock.sendall(b"HELLO\r\n")
            _line(stream), _line(stream)
            sock.sendall(b"INFO STREAMS\r\n")
            while True:
                head, record = stream.read(8), stream.read(512)
                if len(record) < 512 or head[:6] != b"SLINFO":
                    raise SeedLinkError("server did not list its streams")
                count, = struct.unpack(">H", record[30:32])
                offset, = struct.unpack(">H", record[44:46])
                text.append(record[offset:offset + count])
                if head[7:8] != b"*":           # "*" means more to come
                    break
    return parse_streams(b"".join(text), time.time(), max_age)


def parse_streams(xml, now, max_age):
    fresh = set()
    for station in ET.fromstring(xml).iter("station"):
        for s in station.iter("stream"):
            stamp = s.get("end_time", "").replace("/", "-").replace(" ", "T").rstrip("Z")
            try:
                end = dt.datetime.fromisoformat(stamp).replace(tzinfo=dt.timezone.utc)
            except ValueError:
                continue
            if now - end.timestamp() < max_age:
                fresh.add((station.get("network"), station.get("name"),
                           s.get("location", "").strip(), s.get("seedname")))
    return fresh


def _handshake(sock, stream, channels):
    sock.sendall(b"HELLO\r\n")
    log.info("connected: %s / %s", _line(stream), _line(stream))
    stations = {}
    for c in channels:
        stations.setdefault((c.sta, c.net), []).append(c)
    # Send every request at once: one round trip per command would take minutes.
    requests = []
    for (sta, net), chans in stations.items():
        cmds = [f"STATION {sta} {net}"]
        cmds += [f"SELECT {c.loc}{c.cha}.D" for c in chans]
        requests.append(cmds + ["DATA"])
    sock.sendall("".join(c + "\r\n" for cmds in requests for c in cmds).encode())
    accepted = 0
    for cmds in requests:
        replies = [_line(stream) for _ in cmds]
        accepted += all(r.startswith("OK") for r in replies)
    if not accepted:
        raise SeedLinkError("server accepted none of the requested stations")
    sock.sendall(b"END\r\n")
    log.info("streaming %d of %d stations", accepted, len(stations))


def stream_packets(host, port, channels, stop, timeout=60):
    """Yield (key, t0, fs, counts) for ever, reconnecting when the link drops."""
    wait = 1
    while not stop.is_set():
        try:
            with socket.create_connection((host, port), timeout=30) as sock:
                sock.settimeout(timeout)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                with sock.makefile("rb") as stream:
                    _handshake(sock, stream, channels)
                    while not stop.is_set():
                        head = stream.read(8)
                        if len(head) < 8 or head[:2] != b"SL":
                            raise SeedLinkError(f"bad packet header {head!r}")
                        record = stream.read(512)
                        if len(record) < 512:
                            raise SeedLinkError("connection lost mid-packet")
                        wait = 1
                        try:
                            packets = decode(record)
                        except Exception as e:      # one bad record is not fatal
                            log.debug("undecodable record: %s", e)
                            continue
                        yield from packets
        except (OSError, SeedLinkError) as e:
            if stop.is_set():
                return
            log.warning("data feed lost (%s); retrying in %d s", e, wait)
            stop.wait(wait)
            wait = min(wait * 2, 60)
