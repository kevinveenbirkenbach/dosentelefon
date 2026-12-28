#!/usr/bin/env python3
import json
import os
import subprocess
import sys
from pathlib import Path

message = json.load(sys.stdin)
command, settings, folder = os.environ["TAKE"].split("\n")
order, package = (Path(folder, f"{message['id']}.{one}") for one in ("in", "out"))


def run(name, *words, text=""):
    line = [command, name, "--settings", settings, *map(str, words)]
    subprocess.run(line, input=text, text=True, check=True)


run("take", message["sender"], message["id"], order)
package.write_bytes(order.read_bytes().upper())
words = ("--kind", "parcel", "--lives", "1d", "--parcel", package)
run("send", message["sender"], *words, text="here is my work")
