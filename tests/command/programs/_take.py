#!/usr/bin/env python3
import json
import os
import subprocess
import sys

message = json.load(sys.stdin)
command, settings, folder = os.environ["TAKE"].split("\n")
place = f"{folder}/{message['id']}"
words = [command, "take", "--settings", settings, message["sender"], message["id"]]
sys.exit(subprocess.run([*words, place], check=False).returncode)
