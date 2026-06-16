#!/usr/bin/env python3
"""
Python server for the Geospatial Comparison Web Application.
Serves index.html, local geojson files, and dynamic Web Mercator tiles for
imagery.tif and boundaries.tif using rasterio and Pillow.

Usage:
    python server.py [village_directory]
"""

import sys
import os
import json
import re
import io
import math
from pathlib import Path
from http.server import HTTPServer, SimpleHTTPRequestHandler
import numpy as np
import rasterio
from PIL import Image
import geopandas as gpd

# Global Map bounds limit in Web Mercator EPSG:3857
MAP_LIMIT = 20037508.342789244

# Tile cache to keep panning responsive
tile_cache = {}
CACHE_LIMIT = 1024

def find_village_dir():
    """Auto-detect the first valid village directory in data/."""
    data_dir = Path('data')
    if not data_dir.exists():
        return None
    for sub in data_dir.iterdir():
        if sub.is_dir() and (sub / 'input.geojson').exists() and (sub / 'imagery.tif').exists():
            return sub
    return None

def get_tile(src_path, z, x, y, layer_type):
    """
    Generate an XYZ Web Mercator tile (256x256 WebP) from a GeoTIFF.
    Handles arbitrary source CRS by reprojecting on the fly.
    """
    # Calculate Web Mercator bounds for the requested tile coordinates (z, x, y)
    n = 2 ** z
    tile_size = (MAP_LIMIT * 2) / n
    
    minx = -MAP_LIMIT + x * tile_size
    maxx = minx + tile_size
    # Y axis goes top-down in Leaflet/Slippy map tiles, but bottom-up in EPSG:3857
    maxy = MAP_LIMIT - y * tile_size
    miny = maxy - tile_size

    with rasterio.open(src_path) as src:
        # Transform raster bounds to EPSG:3857 to check overlap
        from pyproj import Transformer
        transformer = Transformer.from_crs(src.crs, 'EPSG:3857', always_xy=True)
        
        xs, ys = transformer.transform(
            [src.bounds.left, src.bounds.right, src.bounds.left, src.bounds.right],
            [src.bounds.bottom, src.bounds.bottom, src.bounds.top, src.bounds.top]
        )
        src_left = min(xs)
        src_right = max(xs)
        src_bottom = min(ys)
        src_top = max(ys)

        # Check overlap in EPSG:3857 with a generous 1000m buffer
        buffer = 1000.0
        if (minx > src_right + buffer or maxx < src_left - buffer or
            miny > src_top + buffer or maxy < src_bottom - buffer):
            # No overlap: return a blank transparent tile
            img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
            buf = io.BytesIO()
            img.save(buf, format="WEBP")
            return buf.getvalue()

        # Transform tile bounds from EPSG:3857 to the raster CRS
        transformer_back = Transformer.from_crs('EPSG:3857', src.crs, always_xy=True)
        x_coords, y_coords = transformer_back.transform(
            [minx, maxx, minx, maxx],
            [miny, miny, maxy, maxy]
        )
        tile_left_crs = min(x_coords)
        tile_right_crs = max(x_coords)
        tile_bottom_crs = min(y_coords)
        tile_top_crs = max(y_coords)

        # Get window in native raster CRS
        from rasterio.windows import from_bounds
        window = from_bounds(tile_left_crs, tile_bottom_crs, tile_right_crs, tile_top_crs, transform=src.transform)

        # Read window data with boundless=True
        nodata_val = src.nodata if src.nodata is not None else 0
        src_data = src.read(window=window, boundless=True, fill_value=nodata_val)
        src_transform = src.window_transform(window)

        # Allocate destination array
        dst_shape = (src.count, 256, 256)
        nodata_dst = -9999.0
        dst_data = np.full(dst_shape, nodata_dst, dtype=np.float32)

        # Destination transform for 256x256 in EPSG:3857
        dst_transform = rasterio.transform.from_bounds(minx, miny, maxx, maxy, 256, 256)

        # Perform reprojection on the fly
        from rasterio.warp import reproject, Resampling
        reproject(
            source=src_data,
            destination=dst_data,
            src_transform=src_transform,
            src_crs=src.crs,
            dst_transform=dst_transform,
            dst_crs='EPSG:3857',
            resampling=Resampling.bilinear,
            src_nodata=nodata_val,
            dst_nodata=nodata_dst
        )

        mask = (dst_data != nodata_dst)

        # Process the reprojected bands
        if src.count >= 3:
            # RGB Satellite Imagery
            rgb = dst_data[:3, :, :]
            mask_rgb = mask[:3, :, :].any(axis=0) # True where any channel has valid data
            
            # Replace nodata values with 0
            rgb = np.where(mask[:3, :, :], rgb, 0.0)
            rgb = np.transpose(rgb, (1, 2, 0))
            
            # Normalize to 0-255
            d_min, d_max = rgb.min(), rgb.max()
            if d_max > d_min:
                if d_max <= 1.01:
                    # Normalized float [0.0, 1.0] range
                    rgb = (rgb * 255).astype(np.uint8)
                else:
                    # Scale to 0-255
                    rgb = ((rgb - d_min) / (d_max - d_min) * 255).astype(np.uint8)
            else:
                rgb = rgb.astype(np.uint8)
                
            rgba = np.zeros((256, 256, 4), dtype=np.uint8)
            rgba[:, :, :3] = rgb
            rgba[:, :, 3] = np.where(mask_rgb, 255, 0).astype(np.uint8)
            pil_img = Image.fromarray(rgba, "RGBA")
            
        elif src.count == 1:
            # Grayscale or probability layer (boundaries.tif)
            gray = dst_data[0, :, :]
            mask_gray = mask[0, :, :]
            
            gray = np.where(mask_gray, gray, 0.0)
            
            # Normalize to 0-255
            g_min, g_max = gray.min(), gray.max()
            if g_max > g_min:
                if g_max <= 1.01:
                    gray = (gray * 255).astype(np.uint8)
                else:
                    gray = ((gray - g_min) / (g_max - g_min) * 255).astype(np.uint8)
            else:
                gray = gray.astype(np.uint8)
                
            # Stylize the boundaries layer: cyan color (R=0, G=230, B=255) with opacity matching intensity
            rgba = np.zeros((256, 256, 4), dtype=np.uint8)
            rgba[:, :, 0] = 0
            rgba[:, :, 1] = 230
            rgba[:, :, 2] = 255
            rgba[:, :, 3] = np.where(mask_gray, gray, 0).astype(np.uint8)
            pil_img = Image.fromarray(rgba, "RGBA")
            
        else:
            pil_img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))

        # Save to WebP
        buf = io.BytesIO()
        pil_img.save(buf, format="WEBP", quality=80)
        return buf.getvalue()

def get_cached_tile(layer_type, z, x, y, src_path):
    """Retrieve tile from cache or generate it."""
    key = (layer_type, z, x, y)
    if key in tile_cache:
        return tile_cache[key]
    
    tile_bytes = get_tile(src_path, z, x, y, layer_type)
    
    if len(tile_cache) >= CACHE_LIMIT:
        # FIFO eviction
        first_key = next(iter(tile_cache))
        del tile_cache[first_key]
        
    tile_cache[key] = tile_bytes
    return tile_bytes

class GeospatialRequestHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        # Enable CORS for convenience
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        from urllib.parse import urlparse
        path = urlparse(self.path).path

        # 1. API: Info metadata
        if path == '/api/info':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            
            village_dir = self.server.village_dir
            input_path = village_dir / 'input.geojson'
            
            gdf = gpd.read_file(input_path)
            bounds = gdf.total_bounds  # minx, miny, maxx, maxy (lon, lat)
            center_lon = (bounds[0] + bounds[2]) / 2.0
            center_lat = (bounds[1] + bounds[3]) / 2.0

            info = {
                "village_slug": village_dir.name,
                "center": [center_lat, center_lon],
                "bounds": [[bounds[1], bounds[0]], [bounds[3], bounds[2]]],
                "total_plots": len(gdf),
                "has_predictions": (village_dir / 'predictions.geojson').exists(),
                "has_truths": (village_dir / 'example_truths.geojson').exists(),
                "has_boundaries": (village_dir / 'boundaries.tif').exists()
            }
            self.wfile.write(json.dumps(info).encode('utf-8'))
            return

        # 2. API: GeoJSON layers
        geojson_match = re.match(r'^/api/geojson/(input|predictions|truths)$', path)
        if geojson_match:
            layer = geojson_match.group(1)
            filename = {
                'input': 'input.geojson',
                'predictions': 'predictions.geojson',
                'truths': 'example_truths.geojson'
            }[layer]
            
            file_path = self.server.village_dir / filename
            if not file_path.exists():
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"File not found")
                return
                
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            with open(file_path, 'rb') as f:
                self.wfile.write(f.read())
            return

        # 3. API: Dynamic XYZ Tiles
        tile_match = re.match(r'^/tile/(imagery|boundaries)/([0-9]+)/([0-9]+)/([0-9]+)(?:\.\w+)?$', path)
        if tile_match:
            layer_type = tile_match.group(1)
            z = int(tile_match.group(2))
            x = int(tile_match.group(3))
            y = int(tile_match.group(4))
            
            filename = 'imagery.tif' if layer_type == 'imagery' else 'boundaries.tif'
            src_path = self.server.village_dir / filename
            
            if not src_path.exists():
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"Raster file not found")
                return

            try:
                tile_bytes = get_cached_tile(layer_type, z, x, y, src_path)
                self.send_response(200)
                self.send_header('Content-Type', 'image/webp')
                self.send_header('Cache-Control', 'public, max-age=86400')
                self.end_headers()
                self.wfile.write(tile_bytes)
            except Exception as e:
                print(f"Error rendering tile {z}/{x}/{y}: {e}")
                self.send_response(500)
                self.end_headers()
                self.wfile.write(str(e).encode('utf-8'))
            return

        # Default fallback to serve static files (index.html, etc.)
        super().do_GET()

def run_server(port=8000, village_dir=None):
    if village_dir is None:
        village_dir = find_village_dir()
        if village_dir is None:
            print("Error: No valid village directory found in data/.")
            print("Please download a village bundle and extract it in data/.")
            sys.exit(1)
    else:
        village_dir = Path(village_dir)
        if not village_dir.exists():
            print(f"Error: Directory {village_dir} does not exist.")
            sys.exit(1)

    print(f"Starting server using dataset: {village_dir}")
    print(f"  input.geojson: {'yes' if (village_dir / 'input.geojson').exists() else 'no'}")
    print(f"  imagery.tif: {'yes' if (village_dir / 'imagery.tif').exists() else 'no'}")
    print(f"  boundaries.tif: {'yes' if (village_dir / 'boundaries.tif').exists() else 'no'}")
    print(f"  predictions.geojson: {'yes' if (village_dir / 'predictions.geojson').exists() else 'no'}")
    print(f"  example_truths.geojson: {'yes' if (village_dir / 'example_truths.geojson').exists() else 'no'}")

    server = HTTPServer(('0.0.0.0', port), GeospatialRequestHandler)
    server.village_dir = village_dir
    print(f"\nWeb application is running at: http://localhost:{port}")
    print("Press Ctrl+C to stop the server.")
    
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...")
        server.server_close()

if __name__ == '__main__':
    port = 8000
    village_dir = sys.argv[1] if len(sys.argv) > 1 else None
    run_server(port, village_dir)
