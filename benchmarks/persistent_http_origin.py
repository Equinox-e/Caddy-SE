"""Loopback HTTP/1.1 fixture for verified persistent VPN streams."""

import asyncio
import concurrent.futures
import threading


class PersistentHTTPOrigin:
    def __init__(self, payload, *, tls_context=None):
        self._response = (
            f'HTTP/1.1 200 OK\r\nContent-Length: {len(payload)}\r\n\r\n'.encode() + payload
        )
        self._tls_context = tls_context
        self._ready = concurrent.futures.Future()
        self._clients = set()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        try:
            asyncio.run(self._serve())
        except Exception as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)
            else:
                raise

    async def _serve(self):
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        listener = await asyncio.start_server(
            self._handle, '127.0.0.1', 0, ssl=self._tls_context, limit=8192,
            ssl_handshake_timeout=2 if self._tls_context else None,
            ssl_shutdown_timeout=1 if self._tls_context else None,
        )
        try:
            self._ready.set_result(listener.sockets[0].getsockname()[1])
            await self._stop.wait()
        finally:
            listener.close()
            clients = tuple(self._clients)
            for client in clients:
                client.close()
            await asyncio.gather(*(client.wait_closed() for client in clients), return_exceptions=True)
            await listener.wait_closed()

    async def _handle(self, reader, writer):
        self._clients.add(writer)
        try:
            while True:
                header = await reader.readuntil(b'\r\n\r\n')
                if header.split(b'\r\n', 1)[0] != b'GET /stream HTTP/1.1':
                    return
                writer.write(self._response)
                await writer.drain()
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            finally:
                self._clients.remove(writer)

    def __enter__(self):
        self._thread.start()
        self.server_port = self._ready.result(timeout=3)
        return self

    def __exit__(self, *_):
        self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(timeout=3)
        if self._thread.is_alive():
            raise RuntimeError('persistent fixture origin did not stop')
