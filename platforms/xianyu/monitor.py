"""PC control; see platforms/README.md for device calibration and permissions."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "common"))
from control import main

if __name__ == "__main__":
    main(serial='***REMOVED***', env='XIANYU_ADB_SERIAL', local_port=8777,
         remote_dir='/sdcard/Documents/xianyu_crawler', root=ROOT, repair=False)
