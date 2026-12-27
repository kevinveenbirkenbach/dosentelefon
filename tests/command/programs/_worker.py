#!/usr/bin/env python3
import os
import sys
import time

if os.fork():
    time.sleep(20)
    sys.exit()
with open(os.environ["DIARY"], "a") as diary:
    print("begun", file=diary, flush=True)
    time.sleep(2)
    print("finished", file=diary)
