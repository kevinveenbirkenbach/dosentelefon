#!/usr/bin/env python3
import os
import time
from pathlib import Path

Path(os.environ["DIARY"]).write_text("begun\n")
end = time.monotonic() + 50
while not Path(os.environ["LEAVE"]).exists() and time.monotonic() < end:
    time.sleep(0.05)
