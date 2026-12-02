#!/usr/bin/env python3
"""
Build the end-to-end test fixture from real footage (one-time, ~10 s).

  python tests/e2e/make_fixture.py [SOURCE_DIR]

SOURCE_DIR defaults to ~/Videos/VideoExperiments/DJI20261116_BikeRide and must
contain the DJI Osmo Action 6 clips 0456 / 0457, the Pixel clip + photo and the
Zepp FIT. Short fragments are cut, downscaled to 640x360 and given synthetic
timestamps so that every case below lands at a known place on a short FIT.

Output: tests/e2e/fixture/   (git-ignored: contains personal footage and GPS)
  batch/   one .fit + clips + photos + segments.json   -> batch mode
  single/  one dive .fit + one clip                     -> single-clip mode
  expected.json                                         -> what run_e2e.py checks

Timeline (UTC, local = UTC-5). FIT window 18:30:00-18:31:40, offset_s = +1 s
on every video (debug GUI offset), photo_seconds = 0.5:

  CAM_A  18:29:50  4.6 s: 1.5 s native hyperlapse (silent track) + 3.1 s speech.
                   Starts before the FIT (panel shows --).  Photo P1 at 18:30:10
                   falls inside its hyperlapse part -> clip is split.
  CAM_B  18:30:30  1.5 s hyperlapse, NO audio track            (-> 15x, 22.5 s real)
  P2     18:30:58  standalone photo between clips
  PHONE  18:30:59  2.0 s vertical Pixel clip (rotation metadata), phone audio.
                   Overlaps the first 1 s of CAM_C -> CAM_C carved, camera audio
                   routed onto the phone with a 1.0 s delay (silence before it).
  CAM_C  18:31:00  4.0 s speech at 59.94 fps, 4:3 (480x360). segments.json:
                   3x speedup 1.0-2.5 s, cut 3.0-3.5 s.  -> project fps 60,
                   letterboxed to 640x360.
  CAM_D  18:31:10  1.5 s hyperlapse WITH a digitally silent audio track (15x)

single/: CAM_F 18:32:00, 3.0 s: 1.5 s speech + 1.5 s quiet 1x pause, dive FIT
         18:31:50-18:32:30 with depth -> dive panel, --compress-silent,
         auto-align offset +10 s.
"""

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from fitparse import FitFile
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from fitwriter import write_fit  # noqa: E402

DEFAULT_SRC = Path.home() / "Videos/VideoExperiments/DJI20261116_BikeRide"
FIX = HERE / "fixture"
UTC_OFFSET_H = -5
W, H = 640, 360


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def local_name(utc):
    """DJI file names carry LOCAL time."""
    return (utc + timedelta(hours=UTC_OFFSET_H)).strftime("%Y%m%d%H%M%S")


def cut_cam(src, start, dur, dst, utc, size=(W, H), fps=None, audio="keep", pause=None):
    """Cut [start, start+dur) of a DJI clip -> small H.264 MP4 with DJI-like metadata.
    audio: keep | none.  pause=(t0, t1): attenuate audio there (quiet 1x section)."""
    vf = f"scale={size[0]}:{size[1]}"
    if fps:
        vf += f",fps={fps}"
    args = ["-ss", start, "-t", dur, "-i", src, "-map", "0:v:0"]
    if audio == "keep":
        args += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "96k"]
        if pause:
            args += ["-af", f"volume=enable='between(t,{pause[0]},{pause[1]})':volume=-70dB"]
    else:
        args += ["-an"]
    args += ["-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
             "-metadata", f"creation_time={utc.strftime('%Y-%m-%dT%H:%M:%S.000000Z')}",
             "-metadata", "encoder=DJI OsmoAction6", dst]
    ff(*args)


def make_photo(src_img, dst, local_dt, size):
    img = Image.open(src_img).convert("RGB")
    img.thumbnail(size)
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x9003] = local_dt.strftime("%Y:%m:%d %H:%M:%S")  # DateTimeOriginal
    img.save(dst, quality=85, exif=exif)


def frame_to_photo(video, t, dst, local_dt):
    tmp = dst.with_suffix(".png")
    ff("-ss", t, "-i", video, "-frames:v", "1", "-vf", f"scale={W}:{H}", tmp)
    make_photo(tmp, dst, local_dt, (W, H))
    tmp.unlink()


def main():
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SRC
    cam456 = next(src.glob("DJI_*_0456_D.MP4"))
    cam457 = next(src.glob("DJI_*_0457_D.MP4"))
    pxl_vid = next(src.glob("PXL_*.mp4"))
    pxl_jpg = next(src.glob("PXL_*.jpg"))
    real_fit = next(src.glob("*.fit"))

    shutil.rmtree(FIX, ignore_errors=True)
    batch, single = FIX / "batch", FIX / "single"
    batch.mkdir(parents=True)
    single.mkdir()

    day = datetime(2026, 11, 16)
    T = lambda h, m, s: day + timedelta(hours=h, minutes=m, seconds=s)  # noqa: E731

    # ---- FIT: real records 18:30:00-18:31:40 from the ride (speed, HR, GPS, ...)
    fit_t0, fit_t1 = T(18, 30, 0), T(18, 31, 40)
    keep = ("timestamp", "position_lat", "position_long", "speed", "distance",
            "enhanced_altitude", "heart_rate")
    recs = []
    for m in FitFile(str(real_fit)).get_messages("record"):
        d = {f.name: f.value for f in m}
        if fit_t0 <= d.get("timestamp", day) <= fit_t1:
            recs.append({k: d.get(k) for k in keep})
    write_fit(batch / "ride.fit", recs)

    # ---- batch clips
    cam_a = T(18, 29, 50)
    cut_cam(cam456, 7.4, 4.6, batch / f"DJI_{local_name(cam_a)}_0001_D.MP4", cam_a)
    cam_b = T(18, 30, 30)
    cut_cam(cam457, 10.0, 1.5, batch / f"DJI_{local_name(cam_b)}_0002_D.MP4", cam_b, audio="none")
    cam_c = T(18, 31, 0)
    cam_c_name = f"DJI_{local_name(cam_c)}_0003_D.MP4"
    cut_cam(cam457, 143.0, 4.0, batch / cam_c_name, cam_c, size=(480, 360), fps="60000/1001")
    cam_d = T(18, 31, 10)
    cut_cam(cam457, 20.0, 1.5, batch / f"DJI_{local_name(cam_d)}_0004_D.MP4", cam_d)

    # Phone: Pixel names carry UTC; landscape frames + rotation tag = portrait, like a Pixel
    phone = T(18, 30, 59)
    phone_name = f"PXL_{phone.strftime('%Y%m%d_%H%M%S')}000.mp4"
    tmp = batch / "phone_tmp.mp4"
    ff("-ss", 20.0, "-t", 2.0, "-i", pxl_vid, "-map", "0:v:0", "-map", "0:a:0",
       "-vf", f"scale={W}:{H}", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
       "-c:a", "aac", "-b:a", "96k", "-movflags", "use_metadata_tags",
       "-metadata", "com.android.manufacturer=Google", tmp)
    ff("-display_rotation:v:0", -90, "-i", tmp, "-c", "copy", "-movflags", "use_metadata_tags",
       "-map_metadata", 0, batch / phone_name)
    tmp.unlink()

    # Photos: EXIF DateTimeOriginal is LOCAL time
    p1_utc, p2_utc = T(18, 30, 10), T(18, 30, 58)
    p1_name = f"PXL_{p1_utc.strftime('%Y%m%d_%H%M%S')}000.jpg"   # Pixel names: UTC
    p2_name = f"DJI_{local_name(p2_utc)}_0010_D.JPG"             # DJI names: local
    make_photo(pxl_jpg, batch / p1_name, p1_utc + timedelta(hours=UTC_OFFSET_H), (360, 640))
    frame_to_photo(cam457, 300.0, batch / p2_name, p2_utc + timedelta(hours=UTC_OFFSET_H))

    (batch / "segments.json").write_text(json.dumps({
        "version": 1, "default_factor": 15.0, "offset_s": 1.0, "photo_seconds": 0.5,
        "clips": {cam_c_name: [
            {"start": 1.0, "end": 2.5, "mode": "speedup", "factor": 3.0},
            {"start": 3.0, "end": 3.5, "mode": "cut", "factor": 0.0},
        ]},
    }, indent=2) + "\n")

    # ---- single-clip dive fixture
    cam_f = T(18, 32, 0)
    cut_cam(cam457, 150.0, 3.0, single / f"DJI_{local_name(cam_f)}_0006_D.MP4", cam_f, pause=(1.5, 3.0))
    dive_t0 = T(18, 31, 50)
    dive = []
    for i in range(41):  # 0 -> 6 m -> 0 over 40 s
        depth = 6.0 * (1 - abs(i - 20) / 20.0)
        dive.append({"timestamp": dive_t0 + timedelta(seconds=i), "depth": round(depth, 2),
                     "temperature": 17, "heart_rate": 70 + i})
    write_fit(single / "dive.fit", dive, sport=53)

    # ---- what run_e2e.py should see
    (FIX / "expected.json").write_text(json.dumps({
        "batch": {
            "fit_start": fit_t0.isoformat(), "offset_s": 1.0, "photo_seconds": 0.5,
            # plan order: substrings of each item's file name
            "order": ["_0001_", p1_name, "_0001_", "_0002_", p2_name, phone_name, "_0003_", "_0004_"],
            "phone_real_start": (phone - fit_t0).total_seconds() + 1.0,
            "phone_cam_audio_delay": 1.0,
            # real (FIT) seconds each camera clip covers: hyperlapse 15x, speech 1x
            "real_seconds": {"_0001_": 1.5 * 15 + 3.1, "_0002_": 1.5 * 15, "_0004_": 1.5 * 15},
            "cam_c_slice": [1.0, 2.5],
            "project_fps": 60, "size": [W, H],
            "duration": 4.6 + 0.5 + 1.5 + 0.5 + 2.0 + 1.5 + 1.5,
            "phone_out_window": [4.6 + 0.5 + 1.5 + 0.5, 4.6 + 0.5 + 1.5 + 0.5 + 2.0],
            "cam_c_out_window": [9.1, 10.6],
        },
        "single": {"duration": 1.6, "real_seconds": 3.0, "align_offset": 10.0, "sport": "dive"},
    }, indent=2) + "\n")

    for p in sorted(FIX.rglob("*")):
        if p.is_file():
            print(f"{p.relative_to(FIX)}  ({p.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
