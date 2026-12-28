"""Leaves a large demo scan behind that was ended by force: SIZE DONE

Run it with the sources of an older version, whose database the new one then has to open:

    PYTHONPATH=old/src python packaging/make_old_scan.py 12603 1127
"""

import os
import sys
import time

import sourcefinder
from sourcefinder.app import create_controller


def main(size: int, done: int) -> None:
    controller = create_controller()
    scans = controller.start([f"demo:{size}"], demo=True)
    while (progress := controller.progress(scans)) is None or progress.scanned < done:
        time.sleep(0.05)
    print(sourcefinder.__version__, sourcefinder.__file__, progress, flush=True)
    os._exit(0)


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]))
