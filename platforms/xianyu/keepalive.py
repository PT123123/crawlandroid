"""Watch status and restore the configured device forward; Ctrl+C stops watching."""
import sys
from monitor import main, ROOT

if __name__ == "__main__":
    sys.argv[1:1] = ["status", "--watch"]
    main(serial="***REMOVED***", env="XIANYU_ADB_SERIAL", local_port=8777,
         remote_dir="/sdcard/Documents/xianyu_crawler", root=ROOT)
