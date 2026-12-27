#!/usr/bin/env python3
"""Convert the flat element library (assets/*.png) to true vector SVG
paths (assets-svg/*.svg) with VTracer, so elements scale with clean
hard edges instead of blurry cut-out raster edges. The engine renders
the SVG at the size each scene needs."""
import glob
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "vendor", "vector"))
import vtracer  # noqa: E402

BASE = os.path.dirname(os.path.abspath(__file__))


def vectorize(src, dst):
    c = vtracer.Config()
    c.clustering = "color-cluster"
    c.color_precision = 6
    c.filter_speckle = 8
    c.path_precision = 2
    c.corner_threshold = 60
    c.length_threshold = 4.0
    c.splice_threshold = 45
    c.hierarchical = "stacked"
    c.mode = "spline"
    vtracer.convert_file(src, dst, c)


if __name__ == "__main__":
    os.makedirs(os.path.join(BASE, "assets-svg"), exist_ok=True)
    done, failed = 0, []
    for src in sorted(glob.glob(os.path.join(BASE, "assets", "*.png"))):
        name = os.path.splitext(os.path.basename(src))[0]
        dst = os.path.join(BASE, "assets-svg", name + ".svg")
        try:
            vectorize(src, dst)
            done += 1
            print(name, os.path.getsize(dst))
        except Exception as exc:
            failed.append((name, str(exc)))
    print(f"vectorized {done}, failed {failed}")
