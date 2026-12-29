import base64
import json
import os
import shlex
import socketserver
import stat
import sys
import threading
from typing import Dict, List
from .virtual_device import VirtualAndroidDevice


class _TcpJsonServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True


class VirtualAdbBridge:
    """基于 127.0.0.1 随机端口 TCP 环回的跨平台真实子进程 Fake ADB 服务端。"""

    def __init__(self, devices: List[VirtualAndroidDevice], tmp_dir: str):
        self.devices: Dict[str, VirtualAndroidDevice] = {d.serial: d for d in devices}
        self.device_order = [d.serial for d in devices]
        self.tmp_dir = tmp_dir
        os.makedirs(self.tmp_dir, exist_ok=True)
        shim_name = "adb.cmd" if os.name == "nt" else "adb"
        self.adb_bin = os.path.join(self.tmp_dir, shim_name)
        self.addr = None
        self.command_log = []
        self._server = None
        self._thread = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()
        return False

    def start(self):
        bridge = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                chunks = []
                while True:
                    data = self.request.recv(65536)
                    if not data:
                        break
                    chunks.append(data)
                req = json.loads(b"".join(chunks).decode("utf-8"))
                resp = bridge._handle_args(req.get("args", []))
                self.request.sendall(json.dumps(resp).encode("utf-8"))

        self._server = _TcpJsonServer(("127.0.0.1", 0), Handler)
        host, port = self._server.server_address
        self.addr = f"{host}:{port}"
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self._thread.start()
        self._write_adb_shim()

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        self.addr = None

    def _write_adb_shim(self):
        fake_adb_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_adb.py")
        fake_adb_dir = os.path.dirname(fake_adb_path)
        if os.name == "nt":
            shim = (
                "@echo off\r\n"
                f"set \"VIRTUAL_ADB_ADDR={self.addr}\"\r\n"
                f"\"{sys.executable}\" -B \"{fake_adb_path}\" %*\r\n"
            )
            with open(self.adb_bin, "w", encoding="utf-8") as f:
                f.write(shim)
        else:
            shim = (
                f"#!{sys.executable} -B\n"
                "import os, sys\n"
                f"os.environ['VIRTUAL_ADB_ADDR'] = {self.addr!r}\n"
                f"sys.path.insert(0, {fake_adb_dir!r})\n"
                "import fake_adb\n"
                "raise SystemExit(fake_adb.main())\n"
            )
            with open(self.adb_bin, "w", encoding="utf-8") as f:
                f.write(shim)
            os.chmod(self.adb_bin, os.stat(self.adb_bin).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def _handle_args(self, args: List[str]):
        self.command_log.append(list(args))
        if not args:
            return {"returncode": 1, "stderr": "missing adb command\n"}

        if args[0] == "version":
            return {"returncode": 0, "stdout": "Android Debug Bridge version 1.0.41\n"}

        if args[0] == "devices":
            lines = ["List of devices attached"]
            for serial in self.device_order:
                dev = self.devices[serial]
                lines.append(f"{serial}\t{dev.adb_state}")
            return {"returncode": 0, "stdout": "\n".join(lines) + "\n"}

        if args[0] != "-s" or len(args) < 3:
            return {"returncode": 1, "stderr": f"unsupported adb args: {args}\n"}

        serial = args[1]
        if serial not in self.devices:
            return {"returncode": 1, "stderr": f"error: device '{serial}' not found\n"}
        dev = self.devices[serial]
        sub = args[2:]

        if sub[0] == "pull" and len(sub) >= 3:
            remote, local = sub[1], sub[2]
            if remote not in dev.sdcard:
                return {"returncode": 1, "stderr": f"remote object '{remote}' does not exist\n"}
            if os.path.isdir(local) or local.endswith(os.sep):
                dest = os.path.join(local, os.path.basename(remote))
            else:
                dest = local
            data_b64 = base64.b64encode(dev.sdcard[remote]).decode("ascii")
            return {"returncode": 0, "stdout": f"{remote}: 1 file pulled.\n", "pull_b64": data_b64, "pull_dest": dest}

        if sub[0] == "shell" and len(sub) >= 2:
            return self._handle_shell(dev, sub[1:])

        return {"returncode": 1, "stderr": f"unsupported adb subcommand: {sub}\n"}

    def _handle_shell(self, dev: VirtualAndroidDevice, scmd: List[str]):
        if scmd == ["getprop", "ro.product.device"]:
            return {"returncode": 0, "stdout": dev.model + "\n"}
        if scmd == ["getprop", "ro.product.model"]:
            return {"returncode": 0, "stdout": dev.model + "\n"}
        if scmd == ["getprop", "ro.product.manufacturer"]:
            return {"returncode": 0, "stdout": dev.manufacturer + "\n"}
        if scmd == ["getprop", "ro.product.brand"]:
            return {"returncode": 0, "stdout": dev.brand + "\n"}
        if scmd == ["wm", "size"]:
            return {"returncode": 0, "stdout": dev.get_wm_size_output()}
        if scmd == ["dumpsys", "battery"]:
            return {"returncode": 0, "stdout": dev.get_battery_output()}
        if scmd[:2] == ["screencap", "-p"] and len(scmd) == 3:
            ok = dev.screencap(scmd[2])
            return {"returncode": 0 if ok else 1, "stderr": "" if ok else "screencap failed\n"}
        if scmd[0] == "mv" and len(scmd) == 3:
            ok = dev.mv(scmd[1], scmd[2])
            return {"returncode": 0 if ok else 1, "stderr": "" if ok else "mv failed\n"}
        if scmd[0] == "rm" and len(scmd) == 2:
            dev.rm(scmd[1])
            return {"returncode": 0}
        if scmd[:2] == ["input", "tap"] and len(scmd) == 4:
            dev.tap(int(float(scmd[2])), int(float(scmd[3])))
            return {"returncode": 0}
        if scmd[:2] == ["input", "swipe"] and len(scmd) >= 6:
            dur = int(float(scmd[6])) if len(scmd) >= 7 else 200
            dev.swipe(int(float(scmd[2])), int(float(scmd[3])), int(float(scmd[4])), int(float(scmd[5])), dur)
            return {"returncode": 0}
        if scmd[:2] == ["input", "keyevent"] and len(scmd) == 3:
            dev.keyevent(int(scmd[2]))
            return {"returncode": 0}
        if scmd[:2] == ["input", "text"] and len(scmd) >= 3:
            raw_joined = " ".join(scmd[2:])
            try:
                parts = shlex.split(raw_joined)
                raw_unquoted = " ".join(parts)
            except ValueError:
                raw_unquoted = raw_joined
            decoded = raw_unquoted.replace("%s", " ")
            dev.input_text(decoded, raw_text=raw_unquoted)
            return {"returncode": 0}
        if scmd == ["pm", "list", "packages"]:
            return {
                "returncode": 0,
                "stdout": (
                    "package:com.android.settings\n"
                    "package:com.ss.android.ugc.aweme.plugin\n"
                    f"package:{dev.package_name}\n"
                ),
            }
        if scmd[:2] == ["dumpsys", "package"] and len(scmd) == 3:
            pkg = scmd[2]
            if pkg == dev.package_name:
                out = (
                    "Activity Resolver Table:\n"
                    f"  non-component activity for {dev.package_name}\n"
                    f"  1234abcd {dev.activity_name} filter 5678\n"
                )
                return {"returncode": 0, "stdout": out}
            return {"returncode": 1, "stderr": f"Unknown package: {pkg}\n"}
        if scmd[:3] == ["am", "start", "-n"] and len(scmd) == 4:
            ok = dev.am_start(scmd[3])
            return {"returncode": 0 if ok else 1, "stdout": f"Starting: Intent {{ cmp={scmd[3]} }}\n" if ok else ""}
        if scmd[:2] == ["am", "force-stop"] and len(scmd) == 3:
            dev.am_force_stop(scmd[2])
            return {"returncode": 0}

        return {"returncode": 1, "stderr": f"unsupported shell command: {scmd}\n"}
