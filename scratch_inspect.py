import rasterio
from pathlib import Path

# Auto-detect village dir
data_dir = Path('data')
village_dir = next(sub for sub in data_dir.iterdir() if sub.is_dir() and (sub / 'imagery.tif').exists())

with rasterio.open(village_dir / 'imagery.tif') as src:
    res = {
        "crs": str(src.crs),
        "bounds": {
            "left": src.bounds.left,
            "bottom": src.bounds.bottom,
            "right": src.bounds.right,
            "top": src.bounds.top
        },
        "count": src.count,
        "width": src.width,
        "height": src.height,
        "transform": [float(x) for x in src.transform]
    }

with open(village_dir / 'inspect_output.txt', 'w') as f:
    import json
    json.dump(res, f, indent=2)
print("Done inspecting!")
