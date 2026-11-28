"""Check SSL ownership when the socket-backed constructor fails (Linux)."""
import argparse
from contextlib import ExitStack
import importlib.util
import json
from pathlib import Path
import shlex
import socket
import ssl
import tempfile

spec = importlib.util.spec_from_file_location(
    "managed_helpers", Path(__file__).with_name("managed-smoke.py"))
helpers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helpers)

def check(binary, expected_duplicates):
    with ExitStack() as stack:
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        cert, key = helpers.certificate(folder, 1)
        trace = folder / "worker-stderr"
        wrapper = folder / "worker"
        wrapper.write_text("#!/bin/sh\nexec " + shlex.quote(str(binary.resolve())) +
                           ' "$@" 2>' + shlex.quote(str(trace)) + "\n")
        wrapper.chmod(0o700)
        listener = stack.enter_context(socket.create_server(("127.0.0.1", 0)))
        worker, control = helpers.start(stack, str(wrapper), listener, 1, cert, key)
        helpers.command(control, b"A")
        try:
            peer = helpers.connect(listener.getsockname()[1], cert, timeout=3)
        except (OSError, ssl.SSLError):
            pass
        else:
            peer.close()
            raise AssertionError("injected failure unexpectedly completed TLS")
        helpers.command(control, b"D")
        assert worker.wait(timeout=4) == 0
        stats = [json.loads(line)["tls_constructor_failure"]
                 for line in trace.read_text().splitlines()
                 if line.startswith('{"tls_constructor_failure"')]
        assert stats == [{"injected": 1, "duplicate_free_calls": expected_duplicates}], stats
        print(json.dumps({"constructor_ownership_checked": binary.name, **stats[0]}))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worker", type=Path, help="fixed worker linked with the test shim")
    parser.add_argument("--old-worker", type=Path, help="optional pre-fix regression control")
    args = parser.parse_args()
    if args.old_worker:
        check(args.old_worker, 1)
    check(args.worker, 0)

if __name__ == "__main__":
    main()
