#!/usr/bin/env python3
import base64
import json
import os
import socket
import sys


def _recv_all(sock):
    chunks = []
    while True:
        data = sock.recv(65536)
        if not data:
            break
        chunks.append(data)
    return b"".join(chunks)


def main():
    addr = os.environ.get("VIRTUAL_ADB_ADDR")
    if not addr or ":" not in addr:
        sys.stderr.write("VIRTUAL_ADB_ADDR is not set\n")
        return 1
    host, port_str = addr.rsplit(":", 1)

    payload = json.dumps({"args": sys.argv[1:]}).encode("utf-8")
    with socket.create_connection((host, int(port_str)), timeout=10) as sock:
        sock.sendall(payload)
        sock.shutdown(socket.SHUT_WR)
        raw = _recv_all(sock)

    resp = json.loads(raw.decode("utf-8"))
    if resp.get("pull_b64") is not None and resp.get("pull_dest"):
        dest = resp["pull_dest"]
        parent = os.path.dirname(dest)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(dest, "wb") as f:
            f.write(base64.b64decode(resp["pull_b64"]))
    if resp.get("stdout"):
        sys.stdout.write(resp["stdout"])
    if resp.get("stderr"):
        sys.stderr.write(resp["stderr"])
    return int(resp.get("returncode", 0))


if __name__ == "__main__":
    raise SystemExit(main())
