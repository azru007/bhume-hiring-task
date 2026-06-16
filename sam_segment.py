#!/usr/bin/env python3
"""
SAM Semantic Segmentation Script.
Uses LangSAM from segment-geospatial to segment trees, buildings, and paddy fields
from the local imagery.tif file and outputs them as separate GeoJSON polygon files.
"""

import sys
import os
from pathlib import Path
import rasterio
from rasterio.features import shapes
from shapely.geometry import shape
import geopandas as gpd
import numpy as np

def find_village_dir():
    data_dir = Path('data')
    if not data_dir.exists():
        return None
    for sub in data_dir.iterdir():
        if sub.is_dir() and (sub / 'imagery.tif').exists():
            return sub
    return None

def main():
    village_dir = find_village_dir()
    if not village_dir:
        print("Error: No village directory found in data/ containing imagery.tif.")
        sys.exit(1)
        
    image_path = str(village_dir / 'imagery.tif')
    print(f"Found village directory: {village_dir}")
    print(f"Using imagery file: {image_path}")

    # Import LangSAM
    try:
        from samgeo.text_sam import LangSAM
    except ImportError:
        print("Error: segment-geospatial is not installed or import failed.")
        print("Please ensure it is installed in your uv environment.")
        sys.exit(1)

    print("Initializing LangSAM model (downloading checkpoints if first time)...")
    sam = LangSAM()

    prompts = {
        'trees': 'trees',
        'buildings': 'buildings',
        'paddy_fields': 'paddy fields'
    }

    for key, prompt in prompts.items():
        print(f"\n--- Segmenting {key} (Prompt: '{prompt}') ---")
        temp_output_tif = village_dir / f"temp_mask_{key}.tif"
        output_geojson = village_dir / f"detected_{key}.geojson"
        
        # Run prediction
        try:
            # Predict creates a georeferenced geotiff mask at temp_output_tif
            sam.predict(
                image_path,
                prompt,
                box_threshold=0.24,
                text_threshold=0.24,
                output=str(temp_output_tif)
            )
            
            # Check if temp tif exists
            if not temp_output_tif.exists():
                print(f"Warning: No mask generated for '{prompt}'. Skipping vector conversion.")
                continue

            # Convert TIFF mask to GeoJSON polygons
            print("Converting mask to GeoJSON vector polygons...")
            with rasterio.open(temp_output_tif) as src:
                mask_data = src.read(1)
                mask = mask_data > 0
                
                results = []
                for geom_dict, val in shapes(mask_data, mask=mask, transform=src.transform):
                    results.append({
                        'geometry': shape(geom_dict),
                        'properties': {
                            'class': key,
                            'prompt': prompt
                        }
                    })
                
                if results:
                    gdf = gpd.GeoDataFrame.from_features(results, crs=src.crs)
                    gdf = gdf.to_crs('EPSG:4326')
                    
                    # Optional: simplify geometries to clean up pixel edges
                    # gdf['geometry'] = gdf.geometry.simplify(0.00002)
                    
                    gdf.to_file(output_geojson, driver='GeoJSON')
                    print(f"Successfully saved {len(gdf)} polygons to {output_geojson}")
                else:
                    print(f"No objects detected for prompt '{prompt}'.")

            # Clean up temp raster file
            if temp_output_tif.exists():
                os.remove(temp_output_tif)
                
        except Exception as e:
            print(f"Error segmenting {key}: {e}")

    print("\nAll segmentation tasks finished successfully!")

if __name__ == '__main__':
    main()
