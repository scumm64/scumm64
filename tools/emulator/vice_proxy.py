#!/usr/bin/env python3
"""
vice_proxy.py — TCP fan-out for VICE's single-client text remote monitor.

VICE accepts one monitor connection at a time. A patched build
(VICE 3.10 with the monitor patch) replaces a stale connection with the newest
arrival ("newest connection wins"), which is convenient for one-shot
nc patterns but rules out the natural workflow of running
`tools/emulator/vice_drive.py wait-change` in one terminal while
`tools/emulator/vice_drive.py trigger-verb` runs in another — each opens its
own connection and steals from the other.

This proxy fixes that. It holds one upstream connection to VICE and
fans out every byte VICE produces to every connected downstream
client. Client-to-VICE bytes are forwarded line-by-line under a
short-held lock so two clients can't interleave a single command.

    [drive_a] ─┐
    [drive_b] ─┼─→  vice_proxy.py :6511  ─→  VICE :6510
    [nc shell] ─┘

Usage:
    python3 tools/emulator/vice_proxy.py                         # default 6511 → 6510
    python3 tools/emulator/vice_proxy.py --listen 7000 --upstream 127.0.0.1:6510

Then point clients at the proxy port instead of VICE:
    ViceMonitor(port=6511)               # in vice_drive.py
    nc 127.0.0.1 6511

Caveats:
    - Every client sees every byte VICE sends, including unsolicited
      `trace`/`command` output, watchpoint hit lines, and prompts
      addressed to other clients. Tools that parse output need to
      tolerate noise (vice_drive.py's prompt-anchored reader does).
    - Per-line locking means atomic single commands. For multi-command
      transactions (trigger-verb pokes Var[107..109] then keybuf), prefix
      the block with `BEGIN_TX\n` and end with `END_TX\n` to take an
      exclusive lock for the duration; those marker lines are not
      forwarded to VICE. Without the markers, very fast interleaving
      between clients can split a logical transaction.
    - If the upstream connection drops, the proxy exits. Restart VICE,
      then restart the proxy.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import socket
import sys
import threading
import time
from typing import List


# ---------- socket tuning (shared with replay_record.ProxyClient) ----------
#
# Every monitor exchange is a few small writes each way.  With Nagle on, the
# second small segment of a reply waits for the ACK of the first, and Linux
# delays that ACK up to 40 ms -- so EVERY command cost ~40 ms per TCP hop
# (measured 2026-10-10: `m` 41 ms and `r` 80 ms through this proxy, 0.5 ms and
# 3.5 ms tuned), with the emulator halted for most of it.  Polling held a warp
# replay to ~20% of free-running speed.  Disable Nagle on every socket, and
# re-arm QUICKACK after every recv (Linux clears it on its own).
#
# Once Nagle no longer spaces them out, `x` and the next `r` can share one
# segment; VICE needs its patched monitor_network.c (vice-3.10, "buffered
# command counts as available") or the buffered `r` stalls until another byte
# arrives.

def tune_socket(sock: socket.socket) -> None:
    """TCP_NODELAY on a connected monitor-path socket."""
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    quickack(sock)


def quickack(sock: socket.socket) -> None:
    """Re-arm TCP_QUICKACK (Linux-only, not sticky): call after each recv."""
    opt = getattr(socket, "TCP_QUICKACK", None)
    if opt is not None:
        try:
            sock.setsockopt(socket.IPPROTO_TCP, opt, 1)
        except OSError:
            pass


class ViceProxy:
    def __init__(self, upstream_host: str, upstream_port: int, listen_port: int):
        self.upstream_addr = (upstream_host, upstream_port)
        self.listen_port = listen_port
        self.upstream: socket.socket | None = None
        self.upstream_lock = threading.Lock()      # held while a client owns the bus
        self.clients: List[socket.socket] = []
        self.clients_lock = threading.Lock()
        self.tx_owner: socket.socket | None = None  # client currently inside BEGIN_TX/END_TX

    def connect_upstream(self) -> None:
        # VICE may not be listening yet — retry until it is, so the proxy
        # can be started before x64sc in any order.
        host, port = self.upstream_addr
        print(f"[proxy] waiting for VICE on {host}:{port}...", flush=True)
        attempt = 0
        while True:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.connect(self.upstream_addr)
                tune_socket(s)
                self.upstream = s
                print(f"[proxy] connected upstream to {host}:{port}", flush=True)
                return
            except (ConnectionRefusedError, OSError):
                s.close()
                attempt += 1
                # Quiet during the first second, then chirp every 5s.
                if attempt == 20 or (attempt > 20 and attempt % 100 == 0):
                    print(f"[proxy] still waiting for VICE on {host}:{port}...", flush=True)
                time.sleep(0.05)

    def upstream_reader(self) -> None:
        assert self.upstream is not None
        while True:
            try:
                data = self.upstream.recv(4096)
                quickack(self.upstream)
            except OSError:
                data = b""
            if not data:
                print("[proxy] upstream EOF — exiting", flush=True)
                # Close all clients so they notice.
                with self.clients_lock:
                    for c in self.clients:
                        try:
                            c.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        try:
                            c.close()
                        except OSError:
                            pass
                    self.clients.clear()
                import os
                os._exit(0)
            with self.clients_lock:
                dead = []
                for c in self.clients:
                    try:
                        c.sendall(data)
                    except OSError:
                        dead.append(c)
                for c in dead:
                    self.clients.remove(c)

    def forward_line(self, owner: socket.socket, line: bytes) -> None:
        # BEGIN_TX / END_TX bracket an exclusive client transaction. They
        # lock self.upstream_lock for the duration so other clients can't
        # interleave commands. The marker lines themselves are not sent
        # to VICE.
        stripped = line.strip()
        if stripped == b"BEGIN_TX":
            # Acquire if not already owned by this client.
            if self.tx_owner is owner:
                return
            self.upstream_lock.acquire()
            self.tx_owner = owner
            return
        if stripped == b"END_TX":
            if self.tx_owner is owner:
                self.tx_owner = None
                self.upstream_lock.release()
            return

        if self.tx_owner is owner:
            # Already inside this client's transaction; just send.
            assert self.upstream is not None
            self.upstream.sendall(line)
            return

        # Per-line lock for normal traffic.
        with self.upstream_lock:
            assert self.upstream is not None
            self.upstream.sendall(line)

    def client_handler(self, client: socket.socket, peer: str) -> None:
        print(f"[proxy] client connected: {peer}", flush=True)
        with self.clients_lock:
            self.clients.append(client)
        buf = b""
        try:
            while True:
                try:
                    data = client.recv(4096)
                    quickack(client)
                except OSError:
                    break
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    nl = buf.index(b"\n") + 1
                    line, buf = buf[:nl], buf[nl:]
                    self.forward_line(client, line)
        finally:
            # If this client was holding the TX lock, release it.
            if self.tx_owner is client:
                self.tx_owner = None
                try:
                    self.upstream_lock.release()
                except RuntimeError:
                    pass
            with self.clients_lock:
                if client in self.clients:
                    self.clients.remove(client)
            try:
                client.close()
            except OSError:
                pass
            print(f"[proxy] client disconnected: {peer}", flush=True)

    def serve(self) -> None:
        self.connect_upstream()
        threading.Thread(target=self.upstream_reader, daemon=True).start()

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", self.listen_port))
        srv.listen(8)
        print(f"[proxy] listening on 127.0.0.1:{self.listen_port}", flush=True)

        while True:
            client, addr = srv.accept()
            tune_socket(client)
            peer = f"{addr[0]}:{addr[1]}"
            threading.Thread(target=self.client_handler,
                             args=(client, peer),
                             daemon=True).start()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--listen", type=int, default=6511,
                    help="port to listen for clients on (default 6511)")
    ap.add_argument("--upstream", type=str, default="127.0.0.1:6510",
                    help="VICE remote-monitor address (default 127.0.0.1:6510)")
    args = ap.parse_args()

    host, _, port = args.upstream.partition(":")
    proxy = ViceProxy(host, int(port), args.listen)
    try:
        proxy.serve()
    except KeyboardInterrupt:
        print("[proxy] interrupted, exiting", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
