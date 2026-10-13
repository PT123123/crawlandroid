"""Small shared adb subprocess wrapper for per-device monitor scripts."""
import subprocess


def run_adb(device, *args, **kwargs):
    """Run adb against exactly one serial; never relies on the default device."""
    options = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    options.update(kwargs)
    return subprocess.run(["adb", "-s", device, *args], **options)
