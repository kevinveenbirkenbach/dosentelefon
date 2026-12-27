#!/usr/bin/env python3
import os
import sys
import time
from pathlib import Path

if "WORKER" in os.environ and os.fork():
    sys.exit()
time.sleep(0.6)
Path(os.environ["DIARY"]).write_bytes(sys.stdin.buffer.read())
