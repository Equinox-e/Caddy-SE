"""Exercise controlled HTTP/2 listener handoff in a private Linux network."""
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import os
import hashlib
import json
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading


def certificate(directory, serial):
    cert = directory / f"cert-{serial}.pem"
    key = directory / f"key-{serial}.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec",
         "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "1",
         "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
         "-set_serial", str(serial), "-out", cert, "-keyout", key],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return cert, key


def frame(kind, flags, stream, payload):
    return len(payload).to_bytes(3, "big") + bytes((kind, flags)) + struct.pack("!I", stream) + payload


def read_exact(sock, amount):
    data = b""
    while len(data) < amount:
        part = sock.recv(amount - len(data))
        if not part:
            raise EOFError("unexpected end of HTTP/2 connection")
        data += part
    return data


def read_frame(sock):
    head = read_exact(sock, 9)
    length = int.from_bytes(head[:3], "big")
    return head[3], head[4], int.from_bytes(head[5:], "big") & 0x7fffffff, read_exact(sock, length)


def send_request(sock, port, stream, path):
    authority = f"127.0.0.1:{port}".encode()
    # Indexed GET and HTTPS, then literal path and authority with indexed names.
    headers = (b"\x82\x87\x04" + bytes((len(path),)) + path
               + b"\x01" + bytes((len(authority),)) + authority)
    sock.sendall(frame(1, 5, stream, headers))


def read_body(sock, stream):
    data = b""
    for _ in range(64):
        kind, flags, received, payload = read_frame(sock)
        if kind == 0 and received == stream:
            data += payload
            if flags & 1:
                return data
    raise RuntimeError("no complete HTTP/2 response")


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def start(stack, binary, listener, origin_port, cert, key):
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    stack.callback(parent.close)
    with child:
        process = subprocess.Popen(
            ["/usr/bin/taskset", "-c", "5", binary, "--tls-fd", str(listener.fileno()),
             "127.0.0.1", str(origin_port), cert, key, "--control-fd", str(child.fileno())],
            pass_fds=(listener.fileno(), child.fileno()),
        )
    stack.callback(stop, process)
    parent.settimeout(3)
    assert parent.recv(2) == b"R", f"worker readiness, exit={process.poll()}"
    return process, parent


def command(control, value):
    control.sendall(value)
    assert control.recv(2) == value


def epoll_registered(process, listener):
    fd=listener.fileno()
    root=Path('/proc')/str(process.pid)
    entries=[]
    for entry in (root/'fd').iterdir():
        try:
            if str(entry.readlink())=='anon_inode:[eventpoll]':
                entries.append(entry)
        except FileNotFoundError:
            continue
    assert len(entries)==1
    lines=(root/'fdinfo'/entries[0].name).read_text().splitlines()
    return any(line.startswith('tfd:') and int(line.split()[1])==fd for line in lines)


def connect(port, cert, server_name="127.0.0.1", timeout=3):
    context = ssl.create_default_context(cafile=str(cert))
    context.set_alpn_protocols(["h2"])
    context.check_hostname = server_name == "127.0.0.1"
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as tcp:
        return context.wrap_socket(tcp, server_hostname=server_name)


def client(stack, port, cert, window=None):
    sock = stack.enter_context(connect(port, cert))
    assert sock.selected_alpn_protocol() == "h2"
    assert sock.getpeercert(binary_form=True) == ssl.PEM_cert_to_DER_cert(cert.read_text())
    settings = struct.pack("!HI", 4, window) if window else b""
    sock.sendall(b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n" + frame(4, 0, 0, settings))
    kind, _, stream, _ = read_frame(sock)
    assert (kind, stream) == (4, 0)
    sock.sendall(frame(4, 1, 0, b""))
    if window:
        sock.sendall(frame(8, 0, 0, struct.pack("!I", 16 * 1024 * 1024)))
    return sock


def expect_standby(port, cert):
    try:
        with connect(port, cert, timeout=.20):
            raise AssertionError("worker completed a TLS handshake during standby")
    except TimeoutError:
        pass


def main(binary):
    held = threading.Event()
    release = threading.Event()
    large_done = threading.Event()
    cancel_seen = threading.Event()
    release_drip = threading.Event()
    block = bytes(range(256)) * 64
    blocks = 512
    large_size = blocks * len(block)

    class Origin(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/drip":
                self.send_response(200)
                self.send_header("Content-Length", "65537")
                self.end_headers()
                self.wfile.write(b"a")
                self.wfile.flush()
                if release_drip.wait(4):
                    self.wfile.write(b"b" * 65536)
                return
            if self.path in ("/large", "/cancel-large"):
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8192)
                self.send_response(200)
                self.send_header("Content-Length", str(large_size))
                self.end_headers()
                try:
                    for _ in range(blocks):
                        self.wfile.write(block)
                except OSError:
                    if self.path == "/cancel-large":
                        cancel_seen.set()
                    return
                if self.path == "/large":
                    large_done.set()
                return
            if self.path == "/held":
                held.set()
                if not release.wait(5):
                    return
            body = self.path.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ExitStack() as stack:
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        cert1, key1 = certificate(directory, 1)
        cert2, key2 = certificate(directory, 2)
        origin = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Origin))
        threading.Thread(target=origin.serve_forever, daemon=True).start()
        stack.callback(origin.shutdown)
        stack.callback(release.set)
        stack.callback(release_drip.set)
        listener = stack.enter_context(socket.create_server(("127.0.0.1", 0)))
        port = listener.getsockname()[1]

        old, old_control = start(stack, binary, listener, origin.server_port, cert1, key1)
        expect_standby(port, cert1)
        command(old_control, b"A")
        try:
            with connect(port, cert1, server_name="foreign.test"):
                raise AssertionError("worker accepted an unrelated TLS name")
        except ssl.SSLError:
            pass
        old_client = client(stack, port, cert1)
        send_request(old_client, port, 1, b"/first")
        assert read_body(old_client, 1) == b"/first"

        streaming = client(stack, port, cert1, window=len(block))
        send_request(streaming, port, 1, b"/large")
        digest = hashlib.sha256()
        first_size = 0
        while first_size < len(block):
            kind, flags, stream, payload = read_frame(streaming)
            if kind == 0 and stream == 1:
                assert not flags & 1
                first_size += len(payload)
                digest.update(payload)
        assert first_size == len(block)
        assert not large_done.wait(.2), "origin completed despite the closed stream window"
        send_request(streaming, port, 3, b"/foreground")
        assert read_body(streaming, 3) == b"/foreground"
        expected = hashlib.sha256()
        for _ in range(blocks):
            expected.update(block)
        received = first_size
        largest_frame = 0
        streaming.sendall(frame(8, 0, 1, struct.pack("!I", large_size)))
        while True:
            kind, flags, stream, payload = read_frame(streaming)
            if kind != 0 or stream != 1:
                continue
            digest.update(payload)
            received += len(payload)
            largest_frame = max(largest_frame, len(payload))
            if flags & 1:
                break
        assert received == large_size and digest.digest() == expected.digest()
        expected_frame = int(os.environ.get("BEDOLAGA_EXPECTED_FRAME", "16384"))
        assert expected_frame in (16384, 16375)
        assert largest_frame == expected_frame, f"expected DATA frame {expected_frame}, got {largest_frame}"
        assert large_done.wait(1)

        send_request(streaming, port, 5, b"/cancel-large")
        while True:
            kind, _, stream, payload = read_frame(streaming)
            if kind == 0 and stream == 5 and payload:
                break
        streaming.sendall(frame(3, 0, 5, struct.pack("!I", 8)))
        assert cancel_seen.wait(2), "cancelled stream left upstream open"
        send_request(streaming, port, 7, b"/after-cancel")
        assert read_body(streaming, 7) == b"/after-cancel"

        # The origin waits for the client to see its first byte. Deferring
        # indefinitely until a full DATA frame would deadlock this exchange.
        send_request(streaming, port, 9, b"/drip")
        while True:
            kind, flags, stream, payload = read_frame(streaming)
            if kind == 0 and stream == 9 and payload:
                assert payload == b"a" and not flags & 1
                break
        release_drip.set()
        streaming.sendall(frame(8, 0, 9, struct.pack("!I", 65536)))
        assert read_body(streaming, 9) == b"b" * 65536
        streaming.close()

        command(old_control, b"P")
        expect_standby(port, cert1)
        send_request(old_client, port, 3, b"/paused")
        assert read_body(old_client, 3) == b"/paused"
        command(old_control, b"A")
        rollback = client(stack, port, cert1)
        send_request(rollback, port, 1, b"/resumed")
        assert read_body(rollback, 1) == b"/resumed"
        rollback.close()

        new, new_control = start(stack, binary, listener, origin.server_port, cert2, key2)
        send_request(old_client, port, 5, b"/held")
        assert held.wait(2)
        assert epoll_registered(old, listener), "live listener is missing from old epoll"
        command(old_control, b"D")
        assert old.poll() is None
        assert not epoll_registered(old, listener), "old epoll retained the externally held listener"
        command(new_control, b"A")
        for _ in range(32):
            kind, _, stream, payload = read_frame(old_client)
            if kind == 7:
                assert stream == 0 and struct.unpack("!II", payload[:8]) == (5, 0)
                break
        else:
            raise RuntimeError("old HTTP/2 client did not receive GOAWAY")

        new_client = client(stack, port, cert2)
        send_request(new_client, port, 1, b"/replacement")
        assert read_body(new_client, 1) == b"/replacement"
        assert old.poll() is None
        release.set()
        assert read_body(old_client, 5) == b"/held"
        assert old.wait(timeout=3) == 0
        command(new_control, b"D")
        assert new.wait(timeout=3) == 0
        assert listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 1

    print(json.dumps({
        "standby": True, "pause_and_resume": True, "foreign_sni_rejected": True,
        "goaway_and_inflight_response": True, "replacement_certificate": True,
        "shared_listener_preserved": True, "retired_listener_unregistered": True, "both_workers_drained": True,
        "streamed_bytes": large_size, "largest_data_frame": largest_frame, "upstream_backpressure": True,
        "same_connection_foreground": True, "cancelled_upstream_closed": True,
        "partial_frame_flushed_before_origin_continued": True,
    }))


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
