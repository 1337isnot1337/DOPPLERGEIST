"""Canonical CSV/Parquet and public ADS-B KML/trace importers."""
from functools import lru_cache
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pandas as pd

from .geometry import Track, ecef, velocity_ecef


def unix_time(value):
    if isinstance(value, (float, int, np.number)):
        return float(value)
    return pd.Timestamp(value).timestamp()


def read_kml(path):
    ns = {"k": "http://www.opengis.net/kml/2.2", "gx": "http://www.google.com/kml/ext/2.2"}
    root = ET.parse(path).getroot()
    rows = []
    for placemark in root.findall(".//k:Placemark", ns):
        name = placemark.findtext("k:name", default=Path(path).stem, namespaces=ns)
        for trace in placemark.findall(".//gx:Track", ns):
            timestamps = trace.findall("k:when", ns)
            coords = trace.findall("gx:coord", ns)
            if len(timestamps) != len(coords):
                raise ValueError(f"{path}: KML timestamps and coordinates differ")
            for t, coord in zip(timestamps, coords):
                lon, lat, altitude = map(float, coord.text.split())
                rows.append({"flight_id": name, "time_s": unix_time(t.text),
                             "lat": lat, "lon": lon, "alt_m": altitude})
    return pd.DataFrame(rows)


def read_adsblol_trace(path):
    """tar1090 trace format; trace offsets are seconds, altitude feet, speed knots."""
    import gzip
    raw=Path(path).read_bytes()
    d=json.loads(gzip.decompress(raw) if raw[:2]==b"\x1f\x8b" else raw)
    return adsblol_frame(d)


def adsblol_frame(d):
    """Normalize readsb trace fields using the documented geometric-altitude slot.

    Missing geometric samples use an interpolated geometric-minus-baro offset
    only when this aircraft provides such measurements. A wholly barometric
    trace remains explicitly labelled; it is not silently called geometric.
    """
    valid=[p for p in d["trace"] if isinstance(p[3],(int,float))]
    offsets=[]
    for p in valid:
        geom=p[10] if len(p)>10 else None
        if geom is not None and not (p[6]&8):
            offsets.append((p[0],geom-p[3]))
    offset_array = np.asarray(offsets) if offsets else None
    rows = []
    for p in valid:
        metadata = p[8] if len(p) > 8 and isinstance(p[8], dict) else {}
        geom=p[10] if len(p)>10 else None
        if p[6]&8:
            altitude,basis=p[3],"ellipsoidal"
        elif geom is not None:
            altitude,basis=geom,"ellipsoidal"
        elif offsets:
            altitude=p[3]+np.interp(p[0],offset_array[:,0],offset_array[:,1])
            basis="ellipsoidal_interpolated"
        else:
            altitude,basis=p[3],"barometric"
        # Null measurements are unavailable, not measured zero. Preserve them
        # until position-derived velocities can be inferred after gap splitting.
        speed=p[4]*0.514444 if p[4] is not None else np.nan
        heading=np.deg2rad(p[5]) if p[5] is not None else np.nan
        east,north=(0.0,0.0) if speed==0 else (speed*np.sin(heading),speed*np.cos(heading))
        rate=p[11] if len(p)>11 and p[11] is not None else p[7]
        rows.append({"flight_id": d["icao"],
                     "time_s": d["timestamp"] + p[0], "lat": p[1], "lon": p[2],
                     "alt_m": altitude*0.3048,"speed_mps":speed,"heading_deg":p[5],
                     "east_mps":east,"north_mps":north,
                     "up_mps":rate*0.00508 if rate is not None else np.nan,
                     "typecode":metadata.get("t",d.get("t","")),"altitude_basis":basis})
    return pd.DataFrame(rows)


def _segment_velocity(chunk):
    """Fill only missing ENU components using this gap-split segment's positions."""
    columns=("east_mps","north_mps","up_mps")
    enu=np.column_stack([chunk[name].to_numpy(dtype=float) if name in chunk else
                         np.full(len(chunk),np.nan) for name in columns])
    missing=~np.isfinite(enu)
    counts={name:int(missing[:,i].sum()) for i,name in enumerate(columns)}
    if missing.all():
        # Track's default derivative uses the same segment-local gradient.
        return None,counts
    lat,lon=chunk.lat.to_numpy(),chunk.lon.to_numpy()
    if missing.any():
        times=chunk.time_s.to_numpy()
        xyz=ecef(lat,lon,chunk.alt_m.to_numpy())
        vx,vy,vz=np.gradient(xyz,times-times[0],axis=0).T
        phi,lam=np.deg2rad(lat),np.deg2rad(lon)
        inferred=np.column_stack((
            -np.sin(lam)*vx+np.cos(lam)*vy,
            -np.sin(phi)*np.cos(lam)*vx-np.sin(phi)*np.sin(lam)*vy+np.cos(phi)*vz,
            np.cos(phi)*np.cos(lam)*vx+np.cos(phi)*np.sin(lam)*vy+np.sin(phi)*vz,
        ))
        enu=np.where(missing,inferred,enu)
    return velocity_ecef(lat,lon,*enu.T),counts

# Typical errors of public ADS-B samples and how quickly light aircraft change
# velocity. The values were chosen on real ADSB.lol samples from 2026-09-08 that
# were left out of the fit; results change little for values within a factor of two.
_POSITION_SIGMA_M = 10.0
_VELOCITY_SIGMA_MPS = 1.0
_HORIZONTAL_ACCELERATION = 1.5  # m/s of velocity change after one second
_VERTICAL_ACCELERATION = 1.0
_ROBUST_PASSES = 3
_OUTLIER_SIGMAS = 10.0
_MAX_OUTLIER_FRACTION = 0.05


def _motion_correction(elapsed, position, velocity, measured, acceleration):
    """Return the most likely corrections to one segment's positions and velocities.

    The model is random white acceleration plus independent sample errors. Its
    mean between two samples is the cubic Hermite curve that Track evaluates.
    Each pass gives less weight to samples that disagree with the motion.
    """
    from scipy.linalg import solveh_banded
    count = len(elapsed)
    dt = np.diff(elapsed)
    # Samples a few milliseconds apart carry no motion between them. A floor
    # keeps the equations well conditioned.
    h = np.maximum(dt, 0.1)
    a, b, c = (factor/(h**power*acceleration**2) for factor, power in ((12, 3), (6, 2), (4, 1)))
    ones, zeros = np.ones(count-1), np.zeros(count-1)
    step = np.stack((-ones, -dt, ones, zeros))
    change = np.stack((zeros, -ones, zeros, ones))
    motion = np.zeros((4, 2*count))
    right = np.zeros((2*count, position.shape[1]))
    step_error = np.diff(position, axis=0)-dt[:, None]*velocity[:-1]
    change_error = np.diff(velocity, axis=0)
    step_force = a[:, None]*step_error-b[:, None]*change_error
    change_force = c[:, None]*change_error-b[:, None]*step_error
    for i in range(4):
        right[i:i+2*count-2:2] -= step[i, :, None]*step_force+change[i, :, None]*change_force
        for j in range(i, 4):
            motion[3+i-j, j:j+2*count-2:2] += (a*step[i]*step[j]+c*change[i]*change[j]
                                               -b*(step[i]*change[j]+change[i]*step[j]))
    position_weight = np.full(count, _POSITION_SIGMA_M**-2)
    velocity_weight = np.where(measured, _VELOCITY_SIGMA_MPS**-2, 0.0)
    trust_position = trust_velocity = 1.0
    for remaining in range(_ROBUST_PASSES, -1, -1):
        equations = motion.copy()
        equations[3, ::2] += position_weight*trust_position
        equations[3, 1::2] += velocity_weight*trust_velocity
        solution = solveh_banded(equations, right, check_finite=False)
        moved, turned = solution[::2], solution[1::2]
        if remaining:
            trust_position = 1/(1+np.sum(moved**2, axis=1)/(3*_POSITION_SIGMA_M)**2)
            trust_velocity = 1/(1+np.sum(turned**2, axis=1)/(3*_VELOCITY_SIGMA_MPS)**2)
    return moved, turned


def _segment_motion(chunk, max_gap_s=30.0):
    """Return lat, lon, altitude, velocity and inference counts for one segment.

    A curve forced through every reported position turns position noise into
    velocity error, which the Doppler comparison sees directly: 10 m between
    samples one second apart is 15 m/s in mid-interval. Estimate the motion from
    positions and velocities together, vertical first, instead.

    Reported samples stay unchanged where too many of them disagree with one
    continuous motion, so that inconsistent data remain visible to later checks.
    """
    velocity, counts = _segment_velocity(chunk)
    time, lat, lon, altitude = (chunk[name].to_numpy(dtype=float)
                                for name in ("time_s", "lat", "lon", "alt_m"))
    reported = lat, lon, altitude, velocity, counts
    if (len(time) < 3 or not np.all(np.isfinite(np.column_stack((time, lat, lon, altitude))))
            or not np.all(np.diff(time) > 0)):
        return reported
    elapsed = time-time[0]
    if velocity is None:
        velocity = np.gradient(ecef(lat, lon, altitude), elapsed, axis=0)
    measured = [np.all([np.isfinite(chunk[name].to_numpy(dtype=float)) if name in chunk else
                        np.zeros(len(time), dtype=bool) for name in names], axis=0)
                for names in (("east_mps", "north_mps"), ("up_mps",))]
    up = velocity_ecef(lat, lon, 0.0, 0.0, np.ones(len(time)))
    climb = np.sum(velocity*up, axis=1)[:, None]
    raised, climbed = _motion_correction(elapsed, altitude[:, None], climb, measured[1], _VERTICAL_ACCELERATION)
    moved, turned = _motion_correction(elapsed, ecef(lat, lon, altitude+raised[:, 0]), velocity+climbed*up,
                                       measured[0], _HORIZONTAL_ACCELERATION)
    outlier = np.maximum(np.abs(raised[:, 0]), np.linalg.norm(moved, axis=1)) > _OUTLIER_SIGMAS*_POSITION_SIGMA_M
    if outlier.sum() > max(3, _MAX_OUTLIER_FRACTION*len(time)):
        return reported
    x, y, z = (ecef(lat, lon, altitude+raised[:, 0])+moved).T
    longitude, latitude, height = _geographic().transform(x, y, z)
    estimate = [latitude, longitude, height, velocity+climbed*up+turned]
    if outlier.any():
        # Do not bridge a longer interval than the segment split allows.
        trusted = np.flatnonzero(~outlier)
        edges = np.r_[0, trusted, len(time)-1]
        for first, last in zip(edges[:-1], edges[1:]):
            if last-first > 1 and time[last]-time[first] > max_gap_s:
                for values, original in zip(estimate, (lat, lon, altitude, velocity)):
                    values[first:last+1] = original[first:last+1]
    return *estimate, counts


@lru_cache(maxsize=1)
def _geographic():
    from pyproj import Transformer
    return Transformer.from_crs("EPSG:4978", "EPSG:4979", always_xy=True)


def load_tracks(path, max_gap_s=30.0, type_database=None, bounds=None, time_range=None):
    path = Path(path)
    if path.suffix.lower() == ".kml":
        df = read_kml(path)
    elif path.suffix.lower() in (".json", ".gz"):
        df = read_adsblol_trace(path)
    elif path.suffix.lower() == ".parquet":
        filters=[]
        if bounds:
            west,south,east,north=bounds
            filters += [("lon",">=",west),("lon","<=",east),("lat",">=",south),("lat","<=",north)]
        if time_range:
            filters += [("time_s",">=",time_range[0]),("time_s","<=",time_range[1])]
        df = pd.read_parquet(path,filters=filters or None)
    else:
        df = pd.read_csv(path)
    required = {"time_s", "lat", "lon", "alt_m"}
    if not required.issubset(df):
        raise ValueError(f"{path}: required columns {sorted(required)} (SI units)")
    if "flight_id" not in df:
        df["flight_id"] = path.stem
    df["time_s"] = df.time_s.map(unix_time)
    from .aircraft_types import load_classes, track_class
    types, classes = {}, {}
    if type_database and Path(type_database).suffix.lower() != ".csv":
        # The public ICAO dictionary, icao_aircraft_types.js or .json.
        classes, _ = load_classes(type_database)
    elif type_database:
        # ICAO doc8643-style CSV: designator and engine_type (Jet/Turboprop/Piston).
        table = pd.read_csv(type_database).fillna("")
        types = dict(zip(table.designator, table.engine_type.str.lower()))
    from types import SimpleNamespace
    for code, value in types.items():
        if value in ("jet", "j", "turbofan", "turbojet"):
            classes[str(code).upper()] = "jet"
        elif value in ("piston", "p"):
            classes[str(code).upper()] = "piston"
        elif value in ("turboprop", "turbine", "turboshaft", "t"):
            classes[str(code).upper()] = "turbine"
    tracks, rejected, unknown = [], [], []
    inferred_components={name:0 for name in ("east_mps","north_mps","up_mps")}
    for flight_id, group in df.groupby("flight_id", sort=False):
        group = group.sort_values("time_s").drop_duplicates("time_s")
        group = group.dropna(subset=list(required))
        if group.empty:
            continue
        codes = {str(value).strip().upper() for value in group.typecode.dropna() if str(value).strip()} if "typecode" in group else set()
        labels = {str(value).strip().lower() for value in group.aircraft_class.dropna() if str(value).strip()} if "aircraft_class" in group else set()
        codes = codes or {""}
        labels = labels or {"unclassified"}
        observed = {track_class(SimpleNamespace(typecode=code, aircraft_class=label), classes)
                    for code in codes for label in labels}
        if "jet" in observed:
            rejected.append(str(flight_id))
            continue
        if len(observed) != 1 or not observed.issubset({"piston", "turbine"}):
            unknown.append(str(flight_id))
            continue
        aircraft_class = observed.pop()
        code = sorted(codes)[0]
        chunks = (group.time_s.diff() > max_gap_s).cumsum()
        for index, (_, chunk) in enumerate(group.groupby(chunks)):
            if len(chunk) < 3:
                continue
            lat, lon, altitude, v, counts = _segment_motion(chunk, max_gap_s)
            for name,count in counts.items():
                inferred_components[name]+=count
            identifier = str(flight_id) + (f":{index}" if chunks.max() else "")
            track = Track(identifier, chunk.time_s.to_numpy(), lat, lon, altitude, code, v)
            track.aircraft_class = aircraft_class
            tracks.append(track)
    return tracks, {"rows": len(df), "segments": len(tracks), "known_jets_excluded": rejected,
                    "unknown_types_excluded": unknown,
                    "altitude_basis_counts":df.altitude_basis.value_counts().to_dict() if "altitude_basis" in df else {},
                    "velocity_inferred_components":inferred_components,
                    "velocity_inference_method":"position_gradient_within_gap_split_segment",
                    "unknown_types_retained": False}
