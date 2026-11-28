"""Exercise paused startup, rollback and draining on one inherited listener."""

import argparse
from contextlib import ExitStack
import http.client
import http.server
import json
import os
import select
import socket
import subprocess
import tempfile
import threading


def request(listener, path='/'):
    client = socket.create_connection(listener.getsockname(), timeout=3)
    client.sendall(f'GET {path} HTTP/1.1\r\nHost: local\r\nConnection: close\r\n\r\n'.encode())
    return client


def response(client, expected):
    with http.client.HTTPResponse(client) as reply:
        reply.begin()
        assert reply.status == 200 and reply.read() == expected


def stop(process):
    if process.poll() is None:
        process.kill()
    process.wait(timeout=3)


def start(stack, binary, listener, args, descriptors=()):
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    stack.enter_context(parent)
    parent.settimeout(3)
    with child:
        process = subprocess.Popen(
            [binary, *args, '--control-fd', str(child.fileno())],
            pass_fds=(listener.fileno(), child.fileno(), *descriptors),
        )
    stack.callback(stop, process)
    assert parent.recv(16) == b'R'
    return process, parent


def command(channel, symbol):
    channel.sendall(symbol)
    assert channel.recv(16) == symbol, symbol


def assert_queued(client):
    assert not select.select([client], [], [], .15)[0], 'paused worker accepted request'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--native', required=True)
    args = parser.parse_args()
    entered = threading.Event()
    release = threading.Event()

    class Origin(http.server.BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_GET(self):
            if self.path == '/held':
                entered.set()
                if not release.wait(5):
                    self.send_error(504)
                    return
            body = b'old worker'
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ExitStack() as stack:
        origin = stack.enter_context(http.server.ThreadingHTTPServer(('127.0.0.1', 0), Origin))
        threading.Thread(target=origin.serve_forever, daemon=True).start()
        stack.callback(origin.shutdown)
        stack.callback(release.set)
        listener = stack.enter_context(socket.socket())
        listener.bind(('127.0.0.1', 0))
        listener.listen(32)
        front_fd = str(listener.fileno())
        inode = os.readlink(f'/proc/self/fd/{front_fd}')
        body = stack.enter_context(tempfile.TemporaryFile())
        body.write(b'\x01new worker')
        body.flush()

        old, old_control = start(stack, args.native, listener,
                                 ['--listen-fd', front_fd, '127.0.0.1', str(origin.server_port)])
        with request(listener) as first:
            assert_queued(first)
            command(old_control, b'A')
            response(first, b'old worker')
        held = stack.enter_context(request(listener, '/held'))
        assert entered.wait(3), 'old worker did not start the held request'

        def replacement():
            body.seek(0)
            proc, control = start(stack, args.native, listener,
                                  ['--static-fd', front_fd, str(body.fileno())], (body.fileno(),))
            assert os.readlink(f'/proc/{proc.pid}/fd/{front_fd}') == inode
            return proc, control

        abandoned, abandoned_control = replacement()
        command(old_control, b'P')
        with request(listener) as pending:
            assert_queued(pending)
            command(abandoned_control, b'D')
            assert abandoned.wait(timeout=3) == 0
            command(old_control, b'A')
            response(pending, b'old worker')

        new, new_control = replacement()
        command(old_control, b'P')
        with request(listener) as pending:
            assert_queued(pending)
            command(new_control, b'A')
            response(pending, b'new worker')
        command(old_control, b'D')
        assert not os.path.lexists(f'/proc/{old.pid}/fd/{front_fd}')
        assert old.poll() is None, 'draining worker exited before its request completed'
        with request(listener) as fresh:
            response(fresh, b'new worker')
        release.set()
        response(held, b'old worker')
        assert old.wait(timeout=3) == 0
        command(new_control, b'D')
        assert new.wait(timeout=3) == 0

        invalid, invalid_control = replacement()
        invalid_control.sendall(b'AA')
        assert invalid.wait(timeout=3) == 1
        assert os.readlink(f'/proc/self/fd/{front_fd}') == inode
    print(json.dumps({'complete': True, 'shared_listener': True, 'rollback': True,
                      'inflight_survived': True, 'invalid_command_rejected': True}))


if __name__ == '__main__':
    main()
