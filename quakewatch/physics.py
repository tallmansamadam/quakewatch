"""Distances, travel times, magnitude and shaking-intensity relations."""
import numpy as np

VP = 6.0            # crustal P speed, km/s
VPN = 7.9           # P speed just below the Moho, km/s
VP_VS = 1.73
MOHO_KM = 30.0
DEPTH_KM = 8.0      # early warning cannot resolve depth well, so it is fixed
_SLOWNESS = np.sqrt(1 / VP**2 - 1 / VPN**2)


def distance_km(lat1, lon1, lat2, lon2):
    """Great-circle distance. Accepts scalars or broadcastable arrays."""
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dlat, dlon = p2 - p1, np.radians(np.subtract(lon2, lon1))
    a = np.sin(dlat / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dlon / 2) ** 2
    return 2 * 6371.0 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def p_travel_time(epi_km, depth_km=DEPTH_KM):
    """First P arrival: the faster of the direct wave and the Moho head wave."""
    epi_km = np.asarray(epi_km, dtype=float)
    direct = np.hypot(epi_km, depth_km) / VP
    head = epi_km / VPN + (2 * MOHO_KM - depth_km) * _SLOWNESS
    # The head wave does not exist close in, but is never the faster one there.
    return np.minimum(direct, head)


def s_travel_time(epi_km, depth_km=DEPTH_KM):
    return p_travel_time(epi_km, depth_km) * VP_VS


def magnitude_from_pd(pd_m, epi_km):
    """Magnitude from peak P-wave displacement (Kuyuk & Allen, 2013, GRL)."""
    return 5.39 + 1.23 * np.log10(pd_m * 100) + 1.38 * np.log10(max(epi_km, 5.0))


def pd_from_magnitude(mag, epi_km):
    """Inverse of magnitude_from_pd, in metres. Used by the simulator."""
    return 10 ** ((mag - 5.39 - 1.38 * np.log10(max(epi_km, 5.0))) / 1.23) / 100


def intensity(mag, epi_km, depth_km=DEPTH_KM):
    """Expected Modified Mercalli intensity (Allen, Wald & Worden, 2012)."""
    r = float(np.hypot(epi_km, depth_km))
    rm = -0.209 + 2.042 * np.exp(mag - 5)
    mmi = 2.085 + 1.428 * mag - 1.402 * np.log(np.hypot(r, rm))
    if r > 50:
        mmi += 0.078 * np.log(r / 50)
    return float(np.clip(mmi, 1, 10))
