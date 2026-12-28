"""Load trusted worker code into memory before giving the agent any tools."""

import io
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import zipfile


def start(stream):
    with tempfile.TemporaryDirectory() as staging:
        length = int(stream.readline())
        with zipfile.ZipFile(io.BytesIO(stream.read(length))) as archive:
            archive.extractall(staging)
        sys.path.insert(0, staging)
        from foo_ai.supervisor.worker import work
        from foo_ai.skill import load_skills
        sys.path.pop(0)
        os.chdir("/work")
        subprocess.run(["git", "read-tree", "--reset", "-u", "HEAD"], check=True)
        skills = load_skills(Path.cwd())
    return work(stream, skills)


if __name__ == "__main__":
    with socket.fromfd(0, socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        with open(os.devnull) as null:
            os.dup2(null.fileno(), 0)
        with connection.makefile("rwb") as channel:
            raise SystemExit(start(channel))
