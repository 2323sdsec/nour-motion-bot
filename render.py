#!/usr/bin/env python3
"""CLI for the Arabic motion engine.

Usage:
  python3 render.py "اسم المنتج
  سطر المشهد الأول
  سطر المشهد الثاني" output/video.mp4 [--pack coffee] [--color dark]

First line = product/brand name, following lines = scenes (up to 4).
Pack auto-detected from keywords unless --pack is given
(shawarma, coffee, pizza, burger, delivery).
Colors: dark, cream, green, red.
"""
import argparse
import os

from engine import render_video


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("prompt")
    ap.add_argument("out", nargs="?", default="output/video.mp4")
    ap.add_argument("--pack", default=None)
    ap.add_argument("--color", default="dark")
    ap.add_argument("--cta", default="اطلبها الحين")
    args = ap.parse_args()
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    print(render_video(args.prompt, args.out, pack_name=args.pack,
                       color=args.color, cta=args.cta))


if __name__ == "__main__":
    main()
