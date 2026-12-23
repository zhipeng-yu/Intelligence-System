"""Loaded by the isolated runtime only. Map its HTTPS proxy to Winsock AF_UNIX.

urllib and http.client still do hostname checks and TLS themselves.
No monkey patch here is a security control: raw IP is denied by LPAC and all
addresses are validated by the other end of the socket.
"""
import ctypes as _c
import os as _os
import socket as _socket
import ssl as _ssl

_path = _os.environ["LEDU_HTTPS_SOCKET"].encode("utf8")
_connect = _socket.create_connection
_ws = _c.WinDLL("ws2_32")


def _open(address, timeout=_socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, **options):
    host, port = address
    if (str(port) != "443" or source_address or not isinstance(host, str)
            or "." not in host or not host.rsplit(".", 1)[1][:1].isalpha()):
        return _connect(address, timeout, source_address, **options)
    stream = _socket.socket(1, _socket.SOCK_STREAM)
    addr = _c.create_string_buffer(b"\x01\x00" + _path, 110)
    try:
        if _ws.connect(_c.c_size_t(stream.fileno()), addr, _c.sizeof(addr)):
            raise _c.WinError(_ws.WSAGetLastError())
        if timeout is not _socket._GLOBAL_DEFAULT_TIMEOUT:
            stream.settimeout(timeout)
        return stream
    except BaseException:
        stream.close()
        raise


class _TlsSocket(_ssl.SSLSocket):
    def getpeername(self):
        if self.family != 1:
            return super().getpeername()
        # Windows CPython cannot size sockaddr_un. SSLSocket requires a real
        # connected peer before wrapping the stream, so ask Winsock directly.
        addr, size = _c.create_string_buffer(110), _c.c_int(110)
        if _ws.getpeername(_c.c_size_t(self.fileno()), addr, _c.byref(size)):
            raise _c.WinError(_ws.WSAGetLastError())
        return addr.raw[2:size.value].rstrip(b"\0")


_ssl.SSLContext.sslsocket_class = _TlsSocket
_socket.create_connection = _open
