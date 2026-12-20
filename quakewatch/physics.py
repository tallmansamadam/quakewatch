"""Distances, travel times, magnitude and shaking-intensity relations."""
from functools import lru_cache

import numpy as np

VP = 6.0            # crustal P speed, km/s
VPN = 8.0           # P speed in the mantle below the Moho, km/s
VP_VS = 1.73
MOHO_KM = 30.0      # crust thickness, used when nothing better is known
DEPTH_KM = 8.0      # typical depth, used when nothing better is known
# Depths and crust thicknesses the locator tries. Thin crust matters under
# oceanic islands such as Hawaii, where waves reach the mantle quickly.
DEPTHS_KM = (5.0, 12.0, 20.0, 30.0, 45.0)
MOHOS_KM = (15.0, 32.0)
_TABLE_KM = 1000


def distance_km(lat1, lon1, lat2, lon2):
    """Great-circle distance. Accepts scalars or broadcastable arrays."""
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dlat, dlon = p2 - p1, np.radians(np.subtract(lon2, lon1))
    a = np.sin(dlat / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dlon / 2) ** 2
    return 2 * 6371.0 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


@lru_cache(maxsize=None)
def _p_table(depth, moho):
    """First-P times at 1 km steps for a crust over a uniform mantle."""
    x = np.arange(_TABLE_KM + 1, dtype=float)
    if depth <= moho:
        times = np.hypot(x, depth) / VP
        # Wave that runs along the top of the mantle, where it exists.
        crit = (2 * moho - depth) * VP / np.sqrt(VPN**2 - VP**2)
        head = x / VPN + (2 * moho - depth) * np.sqrt(1 / VP**2 - 1 / VPN**2)
        return np.where(x >= crit, np.minimum(times, head), times)
    # Source in the mantle: one refracted ray; find its angle by bisection.
    lo, hi = np.zeros_like(x), np.full_like(x, (1 - 1e-9) / VPN)
    below, above = depth - moho, moho
    for _ in range(60):
        p = (lo + hi) / 2
        reach = (below * p * VPN / np.sqrt(1 - (p * VPN) ** 2)
                 + above * p * VP / np.sqrt(1 - (p * VP) ** 2))
        lo, hi = np.where(reach < x, p, lo), np.where(reach < x, hi, p)
    # Written in slowness form, the time stays right even where no ray from
    # just under the Moho can reach and the wave runs along it instead.
    p = (lo + hi) / 2
    return (p * x + below * np.sqrt(1 / VPN**2 - p**2)
            + above * np.sqrt(1 / VP**2 - p**2))


def p_travel_time(epi_km, depth_km=DEPTH_KM, moho_km=MOHO_KM):
    """First P arrival time in seconds at an epicentral distance."""
    table = _p_table(float(depth_km), float(moho_km))
    return np.interp(epi_km, np.arange(len(table)), table)


def s_travel_time(epi_km, depth_km=DEPTH_KM, moho_km=MOHO_KM):
    return p_travel_time(epi_km, depth_km, moho_km) * VP_VS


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
