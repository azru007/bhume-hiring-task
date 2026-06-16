import sys
import os
import json
import traceback
from pathlib import Path
import geopandas as gpd
import math

try:
    # Add project root to sys.path
    sys.path.insert(0, str(Path(__file__).parent))
    
    from server import get_tile, find_village_dir, MAP_LIMIT

    village_dir = find_village_dir()
    print(f"Testing on village: {village_dir}")

    # Read geojson to find a tile coordinate that overlaps
    input_path = village_dir / 'input.geojson'
    gdf = gpd.read_file(input_path)
    bounds = gdf.total_bounds  # minx, miny, maxx, maxy (lon, lat)
    center_lon = (bounds[0] + bounds[2]) / 2.0
    center_lat = (bounds[1] + bounds[3]) / 2.0

    # Convert center lat/lon to Web Mercator EPSG:3857
    from pyproj import Transformer
    transformer = Transformer.from_crs('EPSG:4326', 'EPSG:3857', always_xy=True)
    cx, cy = transformer.transform(center_lon, center_lat)

    # Convert to tile coordinates at zoom 15
    z = 15
    n = 2 ** z
    tile_size = (MAP_LIMIT * 2) / n
    x = int((cx + MAP_LIMIT) / tile_size)
    y = int((MAP_LIMIT - cy) / tile_size)

    print(f"Center Web Mercator: ({cx}, {cy})")
    print(f"Requested tile coordinates: z={z}, x={x}, y={y}")

    # Call get_tile for imagery
    print("Calling get_tile for imagery.tif...")
    img_tile = get_tile(village_dir / 'imagery.tif', z, x, y, 'imagery')
    print(f"Imagery tile size: {len(img_tile)} bytes")
    
    # Save imagery tile to check it
    with open('test_imagery_tile.webp', 'wb') as f:
        f.write(img_tile)
    print("Saved test_imagery_tile.webp")

    # Call get_tile for boundaries
    if (village_dir / 'boundaries.tif').exists():
        print("Calling get_tile for boundaries.tif...")
        bound_tile = get_tile(village_dir / 'boundaries.tif', z, x, y, 'boundaries')
        print(f"Boundaries tile size: {len(bound_tile)} bytes")
        with open('test_boundaries_tile.webp', 'wb') as f:
            f.write(bound_tile)
        print("Saved test_boundaries_tile.webp")

    with open('scratch_test_output.txt', 'w') as f:
        f.write("All tile tests passed successfully!")

except Exception as e:
    err_str = traceback.format_exc()
    print("Error occurred:")
    print(err_str)
    with open('scratch_test_output.txt', 'w') as f:
        f.write(err_str)
