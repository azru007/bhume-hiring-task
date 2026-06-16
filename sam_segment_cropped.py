#!/usr/bin/env python3
"""
Segment cropped satellite imagery corresponding to 4 plots.
Uses LangSAM from segment-geospatial to detect trees, buildings, and paddy fields
on a sub-crop of imagery.tif defined by the bounding box of the first 4 plots in input.geojson.
"""

import os
import sys
from pathlib import Path
import rasterio
from rasterio.windows import from_bounds
from rasterio.features import shapes
from shapely.geometry import shape
from shapely.ops import unary_union
import geopandas as gpd
from pyproj import Transformer
from shapely.ops import transform as shp_transform

# Try importing LangSAM
try:
    from samgeo.text_sam import LangSAM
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
    output_geojson_path = Path('masks.geojson')
    
    # 1. Load input GeoJSON plot boundaries
    print(f"Loading plot boundaries from {input_geojson_path}...")
    gdf_plots = gpd.read_file(input_geojson_path)
    
    # Take first 4 plots for testing/memory safety
    print("Selecting the first 4 plots for cropped processing...")
    first_four = gdf_plots.iloc[0:4]
    
    # 2. Extract bounding box and convert to imagery coordinates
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
        
        # Clamp to raster dimensions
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
        
        cropped_tif_path = 'temp_cropped_plots.tif'
        print(f"Writing cropped image to temporary file: {cropped_tif_path}...")
        with rasterio.open(cropped_tif_path, 'w', **meta) as dst:
            dst.write(cropped_data)
            
        raster_crs = src.crs

    # 3. Initialize LangSAM and segment features
    print("\nInitializing LangSAM model (downloading weights if not cached)...")
    sam = LangSAM()
    
    prompts = {
        'trees': 'trees',
        'buildings': 'buildings',
        'paddy_fields': 'paddy fields'
    }
    
    all_features = []
    
    # Set up transformer to map coordinates from imagery CRS back to WGS84
    to_lonlat = Transformer.from_crs(raster_crs, 'EPSG:4326', always_xy=True)
    
    for key, prompt in prompts.items():
        temp_mask_tif = f"temp_mask_{key}.tif"
        print(f"\n--- Segmenting '{key}' (Prompt: '{prompt}') ---")
        
        try:
            # Predict creates a georeferenced geotiff mask at temp_mask_tif
            sam.predict(
                cropped_tif_path,
                prompt,
                box_threshold=0.24,
                text_threshold=0.24,
                output=temp_mask_tif
            )
            
            if not os.path.exists(temp_mask_tif):
                print(f"Warning: No mask generated for '{prompt}'.")
                continue
                
            print("Converting mask TIFF to GeoJSON polygons...")
            with rasterio.open(temp_mask_tif) as mask_src:
                mask_data = mask_src.read(1)
                mask = mask_data > 0
                
                count = 0
                for geom_dict, val in shapes(mask_data, mask=mask, transform=mask_src.transform):
                    poly = shape(geom_dict)
                    
                    # Convert coords to WGS84 (lon/lat)
                    poly_wgs84 = shp_transform(lambda xs, ys, z=None: to_lonlat.transform(xs, ys), poly)
                    
                    all_features.append({
                        'geometry': poly_wgs84,
                        'properties': {
                            'class': key,
                            'prompt': prompt
                        }
                    })
                    count += 1
                
                print(f"Extracted {count} polygons for '{prompt}' class.")
                
            # Clean up mask TIF
            if os.path.exists(temp_mask_tif):
                os.remove(temp_mask_tif)
                
        except Exception as e:
            print(f"Error segmenting '{key}': {e}")

    # 4. Save results to GeoJSON file
    if all_features:
        print(f"\nSaving combined features to {output_geojson_path}...")
        gdf_out = gpd.GeoDataFrame.from_features(all_features, crs='EPSG:4326')
        gdf_out.to_file(output_geojson_path, driver='GeoJSON')
        print(f"Successfully created {output_geojson_path} containing {len(gdf_out)} features.")
    else:
        print("\nNo features were detected in the cropped imagery.")
        
    # Clean up the temporary cropped imagery file
    if os.path.exists(cropped_tif_path):
        os.remove(cropped_tif_path)
        print("Cleaned up temporary cropped TIF file.")

if __name__ == '__main__':
    main()
