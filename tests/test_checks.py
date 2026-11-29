"""Narration levelling (tools/loudness.py) and the picture check (tools/route_line_check.py), on tiny synthetic media."""
import os, subprocess, sys, tempfile, unittest
import numpy as np
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tools import loudness

W, H, FPS = 640, 360, 24


def ffmpeg(*a): subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *a], check=True)


def speechlike(path, secs=8.0, gain=0.03):
    """Quiet 'syllables': 200 Hz bursts with gaps, like narration at about -30 LUFS."""
    t = np.arange(int(secs * 24000)) / 24000
    x = gain * np.sin(2 * np.pi * 200 * t) * (np.sin(2 * np.pi * 3 * t) > 0)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "f32le", "-ar", "24000", "-ac", "1", "-i", "-", path],
                       input=x.astype(np.float32).tobytes(), check=True)


def drive_video(path, line=True, grow=True, audio=None, secs=8.0):
    """A held map view: beige background, a dot travelling right with the red line behind it (or not)."""
    frames = []
    for k in range(int(secs * FPS)):
        f = np.full((H, W, 3), (236, 230, 214), np.uint8)
        u = k / (secs * FPS); x = int(80 + 460 * u); y = H // 2
        if line: f[y - 2:y + 3, 80:(x if grow else 90)] = (214, 32, 32)
        f[y - 7:y + 8, x - 7:x + 8] = (30, 110, 255)
        frames.append(f)
    inp = ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-"]
    if audio: inp += ["-i", audio, "-c:a", "aac", "-shortest"]
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *inp, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", path],
                   input=b"".join(f.tobytes() for f in frames), check=True)


class Loudness(unittest.TestCase):
    def test_levels_quiet_narration_to_target(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = f"{d}/n.wav", f"{d}/n.m4a"
            speechlike(src)
            self.assertLess(loudness.integrated(src), -20)
            ffmpeg("-i", src, "-af", loudness.audio_filter(src), "-t", "8", "-c:a", "aac", out)
            self.assertAlmostEqual(loudness.integrated(out), loudness.TARGET, delta=1.0)

    def test_zero_keeps_it_as_recorded(self):
        self.assertEqual(loudness.audio_filter("unused.wav", 0), "apad")


class RouteLine(unittest.TestCase):
    def run_check(self, **kw):
        with tempfile.TemporaryDirectory() as d:
            v = f"{d}/v.mp4"; drive_video(v, **kw)
            return subprocess.run([sys.executable, f"{ROOT}/tools/route_line_check.py", v], capture_output=True, text=True)

    def test_line_behind_dot_passes(self):
        r = self.run_check(); self.assertEqual(r.returncode, 0, r.stdout)

    def test_missing_line_fails(self):
        r = self.run_check(line=False); self.assertEqual(r.returncode, 1, r.stdout); self.assertIn("missing in 100%", r.stdout)

    def test_line_that_stops_growing_fails(self):
        r = self.run_check(grow=False); self.assertEqual(r.returncode, 1, r.stdout); self.assertIn("grew in 0 of", r.stdout)

    def test_quiet_narration_warns(self):
        with tempfile.TemporaryDirectory() as d:
            speechlike(f"{d}/n.wav"); v = f"{d}/v.mp4"; drive_video(v, audio=f"{d}/n.wav")
            r = subprocess.run([sys.executable, f"{ROOT}/tools/route_line_check.py", v], capture_output=True, text=True)
            self.assertIn("WARN: narration at", r.stdout)


if __name__ == "__main__":
    unittest.main()
