"""Level the narration to a loudness target before it goes into the MP4.

Video sites and phones play back at about -14 LUFS, and the other video tools in this family aim there;
Kokoro narration on its own comes out near -23 LUFS, so a directions video sounded ~9 dB quieter than
everything next to it. Two-pass ffmpeg loudnorm: the first pass measures the narration file, the second
(in the final encode) applies one steady gain where the peaks allow it, gentle levelling where they don't.
"""
import json, subprocess

TARGET, PEAK, LRA = -14.0, -1.5, 11.0


def measure(path, target=TARGET):
    """loudnorm's first pass over an audio file: input_i, input_tp, input_lra, input_thresh, target_offset."""
    err = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", path, "-af",
                          f"loudnorm=I={target}:TP={PEAK}:LRA={LRA}:print_format=json", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    return json.loads(err[err.rindex("{"):err.rindex("}") + 1])


def audio_filter(path, target=TARGET):
    """The -af chain for the final encode. target None or 0 keeps the narration as recorded."""
    if not target: return "apad"
    m = measure(path, target)
    return (f"loudnorm=I={target}:TP={PEAK}:LRA={LRA}:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
            f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true,"
            f"aresample=48000,apad")      # loudnorm works at 192 kHz internally; bring it back to 48 kHz for AAC


def integrated(path):
    """Integrated loudness (LUFS) of a file's audio, as ffmpeg's ebur128 meter reports it."""
    err = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", path, "-map", "0:a:0", "-af", "ebur128",
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    tail = err[err.rfind("Summary:"):]
    return float(tail.split("I:")[1].split("LUFS")[0])
