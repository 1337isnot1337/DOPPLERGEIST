"""Scalar shortcut for repeated Powell evaluations inside warm, unmodified DEMs.
This module does not replace the data provider. Unsupported cases run its full
vector sampler, preserving the provider's errors and source observations.
"""

def point_sampler(terrain):
    import math
    import numpy as np
    from .data_access import CachedTerrain, _terrain_transformer

    original = terrain.sample
    if type(terrain) is not CachedTerrain or any(
            name in vars(terrain) or getattr(getattr(CachedTerrain, name), "__module__", None) != CachedTerrain.__module__
            for name in ("sample", "_raster_sample", "_file")):
        return original

    slot = None

    def setup(north, east):
        tag = f"Copernicus_DSM_COG_30_{'N' if north >= 0 else 'S'}{abs(north):02d}_00_{'E' if east >= 0 else 'W'}{abs(east):03d}_00_DEM"
        path = terrain.root / (tag + ".tif")
        entry = terrain._tile_cache.get(path)
        window = terrain._window
        if (entry is None or window is None or window[0][0] != terrain.geoid_path
                or path.name not in terrain.files or tag not in terrain.catalog):
            return None
        _, pixels, mask, crs, _, _, _ = entry
        _, data, _, _, geo_crs, _ = window
        # Both default Copernicus and EGM08 inputs are longitude/latitude.
        # Never substitute the scalar arithmetic for a real CRS conversion.
        if (type(pixels) is not np.ndarray or type(data) is not np.ma.MaskedArray
                or pixels.dtype != np.float32 or data.dtype != np.float32
                or not all(_terrain_transformer(c).definition.startswith("proj=noop ")
                           for c in (crs, geo_crs))):
            return None
        return north, east, path, entry, window

    def unchanged(path, signature):
        stat = path.stat()
        return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns) == signature

    def sample(lat, lon):
        nonlocal slot
        if (type(lat) is not float or type(lon) is not float
                or not -90 < lat < 90 or not -180 < lon < 180):
            return original(lat, lon)
        north, east = math.floor(lat), math.floor(lon)
        # Fall back across every tile seam, including shifted GLO-90 edges.
        # The widest half pixel is 1/240 degree. This margin is twice that.
        if not (1/120 < lat - north < 1-1/120 and 1/120 < lon - east < 1-1/120):
            return original(lat, lon)
        if (slot is None or slot[0] != north or slot[1] != east
                or terrain._tile_cache.get(slot[2]) is not slot[3] or terrain._window is not slot[4]):
            slot = setup(north, east)
            if slot is None:
                return original(lat, lon)
        _, _, path, entry, window = slot
        sig, dem, mask, _, inverse, width, height = entry
        (geoid_path, geo_sig), data, left, top, _, geo_inverse = window
        try:
            valid = unchanged(path, sig) and unchanged(geoid_path, geo_sig)
        except OSError:
            valid = False
        if not valid:
            return original(lat, lon)
        # Same Affine.__matmul__, same floor and same float32 to float64 casts.
        col, row = inverse @ (lon, lat)
        col, row = math.floor(col), math.floor(row)
        gx, gy = geo_inverse @ (lon, lat)
        gx, gy = math.floor(gx)-left, math.floor(gy)-top
        if (not (0 <= col < width and 0 <= row < height and
                 0 <= gx < data.shape[1] and 0 <= gy < data.shape[0])
                or mask[row, col] or data[gy, gx] is np.ma.masked):
            return original(lat, lon)
        elevation = float(dem[row, col]) + float(data[gy, gx])
        if not math.isfinite(elevation):
            return original(lat, lon)
        terrain._tile_cache.move_to_end(path)
        terrain.last_sample_files = {"tileList.txt", geoid_path.name, path.name}
        terrain.last_sample_ocean_tiles = set()
        return elevation

    return sample
