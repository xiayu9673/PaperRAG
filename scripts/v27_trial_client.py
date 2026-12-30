"""Minimal local-only client for the synthetic v2.7 trial (standard library)."""

import argparse
import json
import socket
from pathlib import Path


def ask(endpoint, token, command):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(90)
        conn.connect(str(endpoint))
        conn.sendall(json.dumps([token, command], ensure_ascii=False).encode() + b"\n")
        return json.loads(conn.makefile("rb").readline())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("socket", type=Path)
    parser.add_argument("token")
    parser.add_argument("command", nargs="+")
    args = parser.parse_args()
    print(json.dumps(ask(args.socket, args.token, args.command), ensure_ascii=False))
