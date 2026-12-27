#!/usr/bin/env python3
import json
import os
import subprocess
import sys

message = json.load(sys.stdin)
command = [*json.loads(os.environ["SEND"]), message["sender"]]
command += ["--kind", "receipt", "--lives", "1h"]
sys.exit(subprocess.run(command, input=b"I have it", check=False).returncode)
