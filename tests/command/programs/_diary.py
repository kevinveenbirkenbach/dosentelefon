#!/usr/bin/env python3
import json
import os
import sys
import time
from pathlib import Path

diary = Path(os.environ["DIARY"])
message = json.load(sys.stdin)
known = [json.loads(line)["message"] for line in diary.read_text().splitlines()]
with diary.open("a") as file:
    file.write(json.dumps({"arguments": sys.argv[1:], "message": message}) + "\n")
if message["text"].startswith("sleep"):
    time.sleep(3)
if message["text"].startswith("fail once") and message not in known:
    sys.exit(1)
