#!/usr/bin/env python3
"""
Quick end-to-end check of workout_overlay on the condensed fixture.

  ~/dashboard-env/bin/python tests/e2e/run_e2e.py [-v]

Runs the real CLI entry point (workout_overlay.main) twice, in-process:
  1. batch mode on fixture/batch with --keep-camera-audio
  2. single-clip mode on fixture/single with --compress-silent (dive FIT)
then checks the render plan, time mapping and the output files.
Build the fixture first with tests/e2e/make_fixture.py.  -v prints the full log.
"""

import contextlib
import glob
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
FIX = HERE / "fixture"
OUT = FIX / "out"
sys.path.insert(0, str(REPO))
import workout_overlay as wo  # noqa: E402

VERBOSE = "-v" in sys.argv
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))


def approx(a, b, tol):
    return a is not None and abs(a - b) <= tol


# ---------------------------------------------------------------- media helpers
def probe(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,width,height,avg_frame_rate,duration", "-of", "json", str(path)], text=True)
    streams = json.loads(out)["streams"]
    v = next(s for s in streams if s["codec_type"] == "video")
    a = next((s for s in streams if s["codec_type"] == "audio"), None)
    # avg_frame_rate: r_frame_rate turns into e.g. 300/1 when clip joins are a few ms off-grid
    num, den = v["avg_frame_rate"].split("/")
    return {"w": v["width"], "h": v["height"], "fps": float(num) / float(den),
            "vdur": float(v["duration"]), "adur": float(a["duration"]) if a else None}


def mean_volume(path, t0, t1):
    err = subprocess.run(["ffmpeg", "-ss", str(t0), "-t", str(t1 - t0), "-i", str(path), "-vn",
                          "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True).stderr
    m = re.search(r"mean_volume: (\S+) dB", err)
    return float(m.group(1)) if m else None


def gray_frame(path, t, w, h):
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(path),
                                   "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"])
    return np.frombuffer(raw, np.uint8).reshape(h, w).astype(float)


# ---------------------------------------------------------------- run helpers
captured = {"plans": [], "time_totals": []}
_orig_plan, _orig_map = wo.build_batch_plan, wo.build_time_map


def _plan_spy(*a, **k):
    res = _orig_plan(*a, **k)
    captured["plans"].append(res[0])
    return res


def _map_spy(segments):
    res = _orig_map(segments)
    captured["time_totals"].append(res[2])
    return res


wo.build_batch_plan, wo.build_time_map = _plan_spy, _map_spy


def run_cli(argv):
    """Run workout_overlay.main() with argv; return (seconds, log, exception)."""
    log = io.StringIO()
    t = time.perf_counter()
    exc = None
    old_argv = sys.argv
    sys.argv = ["workout_overlay.py"] + [str(x) for x in argv]
    # ffmpeg child processes write to fd 2 directly: send it to a log file
    sys.stderr.flush()
    saved_fd2 = os.dup(2)
    with open(OUT / "ffmpeg_stderr.log", "a") as errlog:
        if not VERBOSE:
            os.dup2(errlog.fileno(), 2)
        try:
            with contextlib.redirect_stdout(log):
                wo.main()
        except BaseException as e:  # noqa: BLE001 - report everything, incl. SystemExit
            exc = e
        finally:
            sys.stderr.flush()
            os.dup2(saved_fd2, 2)
            os.close(saved_fd2)
            sys.argv = old_argv
    if VERBOSE:
        print(log.getvalue())
    return time.perf_counter() - t, log.getvalue(), exc


def name_of(item):
    return os.path.basename(item.get("orig_path") or item["path"])


# ---------------------------------------------------------------- tests
def test_batch(exp):
    out = OUT / "batch.mp4"
    secs, log, exc = run_cli(["--batch", FIX / "batch", "--keep-camera-audio", "-o", out])
    check("batch: render completes", exc is None, repr(exc) if exc else f"{secs:.1f}s")
    if exc is not None or not captured["plans"]:
        return secs
    plan = captured["plans"][-1]

    names = [name_of(e) for e in plan]
    order_ok = len(names) == len(exp["order"]) and all(s in n for s, n in zip(exp["order"], names))
    check("batch: plan order (mid-clip photo split, phone carve)", order_ok, " | ".join(names))

    # real (FIT) seconds per camera clip: hyperlapse/no-audio/silent-track mapping
    for key, want in exp["real_seconds"].items():
        item = next((e for e in plan if e["kind"] == "video_slice" and key in name_of(e)), None)
        with contextlib.redirect_stdout(io.StringIO()):
            got = _orig_map(item["segments"])[2] if item else None
        tol = 1.0 if key == "_0001_" else 0.3
        check(f"batch: clip {key.strip('_')} covers {want:g}s of FIT time", approx(got, want, tol),
              f"got {got:.2f}s" if got is not None else "clip missing")

    phone = next((e for e in plan if e.get("is_phone")), None)
    check("batch: segments.json offset_s applied (phone placement)",
          phone and approx(phone["sort_key"], exp["phone_real_start"], 0.05),
          f"sort_key {phone['sort_key']:.2f}s, want {exp['phone_real_start']:g}s" if phone else "no phone")
    check("batch: camera audio routed onto phone with delay",
          phone and approx(phone.get("cam_audio_delay"), exp["phone_cam_audio_delay"], 0.05),
          f"delay {phone.get('cam_audio_delay')}" if phone else "")

    cam_c = next((e for e in plan if "_0003_" in name_of(e)), None)
    check("batch: carved + marker-compressed slice of clip 0003",
          cam_c and approx(cam_c["t0"], exp["cam_c_slice"][0], 0.1) and approx(cam_c["t1"], exp["cam_c_slice"][1], 0.1),
          f"{cam_c['t0']:.2f}-{cam_c['t1']:.2f}s" if cam_c else "missing")

    check("batch: project fps chosen from fastest camera", f"Project fps   : {exp['project_fps']}" in log,
          (re.search(r"Project fps\s*: \S+", log) or [""])[0])
    check("batch: clip before FIT start reported (panel shows --)", "outside the FIT recording" in log)
    check("batch: segments.json photo_seconds used", f"Photo seconds : {exp['photo_seconds']:g}" in log)

    if not out.exists():
        check("batch: output file exists", False)
        return secs
    p = probe(out)
    check("batch: output size/fps", (p["w"], p["h"]) == tuple(exp["size"]) and approx(p["fps"], exp["project_fps"], 0.2),
          f"{p['w']}x{p['h']} @ {p['fps']:.2f} avg")
    check("batch: output duration", approx(p["vdur"], exp["duration"], 0.25),
          f"{p['vdur']:.2f}s, want {exp['duration']:.2f}s")
    check("batch: audio/video same length", approx(p["adur"], p["vdur"], 0.1),
          f"audio {p['adur']}s video {p['vdur']:.2f}s")

    w0, w1 = exp["phone_out_window"]
    quiet, loud = mean_volume(out, w0 + 0.1, w0 + 0.9), mean_volume(out, w0 + 1.15, w1 - 0.1)
    check("batch: phone audio = silence, then camera audio at +1s",
          quiet is not None and loud is not None and quiet < -50 and loud > -40,
          f"first {quiet} dB, then {loud} dB")

    c0, c1 = exp["cam_c_out_window"]
    fr = gray_frame(out, (c0 + c1) / 2, p["w"], p["h"])
    bar, mid = fr[:150, :60].mean(), fr[:150, 200:440].mean()
    check("batch: 4:3 clip letterboxed into 16:9", bar < 12 and mid > 25, f"bar {bar:.0f}, picture {mid:.0f}")
    return secs


def test_single(exp):
    video = next((FIX / "single").glob("*.MP4"))
    out = OUT / "single.mp4"
    captured["time_totals"].clear()
    secs, log, exc = run_cli([video, FIX / "single" / "dive.fit", "--compress-silent", "-o", out])
    check("single: render completes", exc is None, repr(exc) if exc else f"{secs:.1f}s")
    if exc is not None:
        return secs
    m = re.search(r"offset\s+=\s+(-?[\d.]+) s", log)
    got_off = float(m.group(1)) if m else None
    check("single: auto-align with --compress-silent", approx(got_off, exp["align_offset"], 0.5),
          f"offset {got_off}" if m else "auto-align found no start time")
    check("single: dive panel auto-detected", f"Panel sport   : {exp['sport']}" in log)
    real = captured["time_totals"][-1] if captured["time_totals"] else None
    check("single: --compress-silent keeps FIT time 1:1", approx(real, exp["real_seconds"], 0.2),
          f"{real:.2f}s of FIT time" if real is not None else "")
    if out.exists():
        p = probe(out)
        check("single: output duration (pause compressed)", approx(p["vdur"], exp["duration"], 0.15),
              f"{p['vdur']:.2f}s, want {exp['duration']:g}s")
    else:
        check("single: output file exists", False)
    return secs


def main():
    if not (FIX / "expected.json").exists():
        sys.exit("Fixture missing: run  ~/dashboard-env/bin/python tests/e2e/make_fixture.py")
    exp = json.loads((FIX / "expected.json").read_text())
    OUT.mkdir(exist_ok=True)
    (OUT / "ffmpeg_stderr.log").unlink(missing_ok=True)
    tmpdir = tempfile.gettempdir()
    before = set(glob.glob(os.path.join(tmpdir, "*")))
    t = time.perf_counter()

    t_batch = test_batch(exp["batch"])
    t_single = test_single(exp["single"])

    leaked = set(glob.glob(os.path.join(tmpdir, "*"))) - before
    check("no temp files left behind", not leaked, ", ".join(sorted(leaked))[:200])

    width = max(len(n) for n, _, _ in results)
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name:<{width}}  {detail}")
    n_fail = sum(1 for _, ok, _ in results if not ok)
    print(f"\n{len(results) - n_fail}/{len(results)} passed  |  batch {t_batch:.1f}s, single {t_single:.1f}s, "
          f"total {time.perf_counter() - t:.1f}s  |  outputs in {OUT}")
    sys.exit(1 if n_fail else 0)


if __name__ == "__main__":
    main()
