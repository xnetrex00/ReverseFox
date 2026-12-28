"""Puts large demo scans that wait to be resumed into a database: DATABASE COUNT SIZE"""

import sys
import time
from pathlib import Path

from sourcefinder.app import create_controller


def main(database: Path, count: int, size: int) -> None:
    controller = create_controller(database=database)
    try:
        scans = controller.start([f"demo:{size + n}" for n in range(count)], demo=True)
        time.sleep(2)
        controller.stop()
        while (progress := controller.progress(scans)) is None or progress.state.is_active:
            time.sleep(0.1)
        print(len(scans), "scans,", progress)
    finally:
        controller.shutdown()


if __name__ == "__main__":
    main(Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]))
