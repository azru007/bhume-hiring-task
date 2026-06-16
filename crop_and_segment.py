#!/usr/bin/env python3
"""
Segment cropped satellite imagery corresponding to the first 4 plots from input.geojson.
This script slices a small crop of the heavy imagery.tif to prevent running out of RAM,
segments it automatically using Meta's Segment Anything Model (SamGeo), and converts
the resulting masks.shp to masks.geojson.
"""

import os
import sys
from pathlib import Path
import rasterio
from rasterio.windows import from_bounds
import geopandas as gpd
from shapely.ops import unary_union
import torch

# Try importing SamGeo
try:
    from samgeo import SamGeo
except ImportError:
    print("Error: segment-geospatial is not installed or import failed.")
    print("Please install it using: uv add segment-geospatial")
    sys.exit(1)

# Import geospatial helpers from the kit
try:
    from bhume.geo import geom_to_imagery_crs, open_imagery
except ImportError:
    print("Error: bhume modules not found. Ensure you are running in the starter kit directory.")
    sys.exit(1)

def find_village_dir():
    data_dir = Path('data')
    if not data_dir.exists():
        return None
    for sub in data_dir.iterdir():
        if sub.is_dir() and (sub / 'imagery.tif').exists() and (sub / 'input.geojson').exists():
            return sub
    return None

def main():
    village_dir = find_village_dir()
    if not village_dir:
        print("Error: Could not locate a valid village folder in data/ containing imagery.tif and input.geojson.")
        sys.exit(1)
        
    print(f"Using village directory: {village_dir}")
    
    input_geojson_path = village_dir / 'input.geojson'
    imagery_path = village_dir / 'imagery.tif'
    
    # 1. Load input GeoJSON plot boundaries
    print(f"Loading plot boundaries from {input_geojson_path}...")
    gdf_plots = gpd.read_file(input_geojson_path)
    
    # Take first 4 plots for testing/memory safety
    print("Selecting the first 4 plots for cropped processing...")
    first_four = gdf_plots.iloc[0:4]
    
    cropped_tif_path = 'temp_cropped_plots.tif'
    temp_masks_tif = 'temp_masks.tif'
    
    # 2. Extract bounding box and crop imagery.tif
    print(f"Opening imagery raster: {imagery_path}...")
    with open_imagery(imagery_path) as src:
        # Combine the 4 plots to get a unified shape
        combined_geom_4326 = unary_union(first_four.geometry)
        
        # Project geometry to imagery native CRS (e.g. EPSG:3857)
        print("Reprojecting plot geometry to imagery coordinate system...")
        geom_img_crs = geom_to_imagery_crs(src, combined_geom_4326)
        
        # Get bounding box in imagery CRS
        minx, miny, maxx, maxy = geom_img_crs.bounds
        
        # Add 30 meter padding around the plots
        pad_m = 30.0
        left, bottom, right, top = minx - pad_m, miny - pad_m, maxx + pad_m, maxy + pad_m
        
        # Clamp bounds to raster extent
        dl, db, dr, dt = src.bounds
        left = max(left, dl)
        bottom = max(bottom, db)
        right = min(right, dr)
        top = min(top, dt)
        
        # Create pixel window
        print("Calculating raster pixel crop window...")
        window = from_bounds(left, bottom, right, top, transform=src.transform)
        window = window.round()
        
        # Read the cropped region (RGB bands)
        print(f"Cropping imagery.tif (window bounds: col_off={window.col_off}, row_off={window.row_off}, width={window.width}, height={window.height})...")
        cropped_data = src.read([1, 2, 3], window=window, boundless=True, fill_value=0)
        cropped_transform = src.window_transform(window)
        
        # Create metadata for the temporary cropped TIF file
        meta = src.meta.copy()
        meta.update({
            'driver': 'GTiff',
            'height': window.height,
            'width': window.width,
            'transform': cropped_transform,
            'count': 3
        })
        
        print(f"Writing cropped image to temporary file: {cropped_tif_path}...")
        with rasterio.open(cropped_tif_path, 'w', **meta) as dst:
            dst.write(cropped_data)

    # 3. Initialize SamGeo and run segment generation
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"\nInitializing SamGeo on device: {device}...")
    
    # We use vit_h model by default, but it can be changed to vit_b if GPU RAM is constrained.
    sam = SamGeo(
        model_type="vit_h",
        device=device
    )
    
    print(f"Generating segmentation masks for cropped image...")
    sam.generate(cropped_tif_path, output=temp_masks_tif)
    
    print("Vectorizing raster masks to shapefile 'masks.shp'...")
    sam.tiff_to_vector(temp_masks_tif, "masks.shp")

    # 4. Convert Shapefile to GeoJSON with correct WGS84 projection
    input_shp = "masks.shp"
    output_geojson = "masks.geojson"

    try:
        print(f"Reading generated shapefile: {input_shp}...")
        gdf = gpd.read_file(input_shp)

        # Reproject to EPSG:4326 (WGS84 lat/lon) if not already in that CRS
        if gdf.crs and gdf.crs.to_epsg() != 4326:
            gdf = gdf.to_crs("EPSG:4326")
            print("Reprojected data to EPSG:4326 for GeoJSON output.")
        elif not gdf.crs:
            print("Warning: Input shapefile has no CRS defined. Assuming WGS84 for GeoJSON.")

        gdf.to_file(output_geojson, driver="GeoJSON")
        print(f"'{input_shp}' successfully converted to '{output_geojson}' with corrected projection.")

        # Offer download of the GeoJSON file if running in Google Colab environment
        try:
            # pyrefly: ignore [missing-import]
            from google.colab import files
            files.download(output_geojson)
            print(f"'{output_geojson}' is available for download.")
        except ImportError:
            print(f"'{output_geojson}' saved locally in the current directory.")

    except Exception as e:
        print(f"Error converting or processing vector data: {e}")

    # 5. Clean up temporary files
    print("\nCleaning up temporary files...")
    for file_to_remove in [cropped_tif_path, temp_masks_tif]:
        if os.path.exists(file_to_remove):
            os.remove(file_to_remove)
            
    # Remove ESRI shapefile files
    for ext in ['.shp', '.shx', '.dbf', '.prj', '.cpg']:
        shp_file = Path(f"masks{ext}")
        if shp_file.exists():
            shp_file.unlink()
            
    print("Cleanup complete!")

if __name__ == '__main__':
    main()
