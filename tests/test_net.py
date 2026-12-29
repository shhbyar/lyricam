import json
import select
import shutil
import socket
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lyricam import lyrics, net


# ---- parsing --------------------------------------------------------------------------------
def test_parse_proxy_forms():
    p = net.parse_proxy("socks5h://user:p%40ss@127.0.0.1:1080")
    assert (p.scheme, p.host, p.port, p.username, p.password) == ("socks5h", "127.0.0.1", 1080, "user", "p@ss")
    assert str(p) == "socks5h://user:***@127.0.0.1:1080"          # password never printed
    assert net.parse_proxy("10.0.0.2:9050").scheme == "socks5h"     # bare host:port -> SOCKS with remote DNS
    assert net.parse_proxy("socks5://localhost").port == 1080
    assert net.parse_proxy("http://proxy.example:3128").port == 3128
    assert net.parse_proxy("http://proxy.example").port == 8080
    for word in ("", "none", "DIRECT", "off"):
        assert net.parse_proxy(word) is None
    for bad in ("ftp://x:1", "socks5://", "socks5://host:notaport"):
        with pytest.raises(ValueError):
            net.parse_proxy(bad)


def test_configure_reports_problems_but_keeps_working():
    assert net.configure("ftp://x:1") and "ignored" in net.configure("ftp://x:1")
    assert net.configure("socks5h://127.0.0.1:1080") is None and "socks5h://127.0.0.1:1080" in net.describe()
    assert net.configure("none") is None and "direct" in net.describe()
    assert net.configure(None) is None


def test_environment_socks_proxy(monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ALL_PROXY", "socks5h://10.1.1.1:1081")
    assert net.configure(None) is None and "socks5h://10.1.1.1:1081" in net.describe() and "environment" in net.describe()
    monkeypatch.setenv("ALL_PROXY", "http://10.1.1.1:3128")          # plain HTTP proxies: stdlib handles those
    net.configure(None)
    assert "defaults" in net.describe()


# ---- test servers -------------------------------------------------------------------------------
class Upstream(ThreadingHTTPServer):
    """Pretends to be LRCLIB."""
    daemon_threads = True

    def __init__(self, tls=None):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"path": self.path, "host": self.headers.get("Host")}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        super().__init__(("127.0.0.1", 0), H)
        if tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(*tls)
            self.socket = ctx.wrap_socket(self.socket, server_side=True)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def port(self):
        return self.server_address[1]


class FakeSocks5(threading.Thread):
    """Minimal SOCKS5 server; routes maps the requested host name/IP to a real (host, port)."""

    def __init__(self, routes, auth=None):
        super().__init__(daemon=True)
        self.routes, self.auth, self.seen = routes, auth, []
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        self.start()

    def run(self):
        while True:
            conn, _ = self.srv.accept()
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    @staticmethod
    def recv(conn, n):
        data = b""
        while len(data) < n:
            chunk = conn.recv(n - len(data))
            if not chunk:
                raise ConnectionError
            data += chunk
        return data

    def handle(self, conn):
        try:
            _, n = self.recv(conn, 2)
            self.recv(conn, n)
            if self.auth:
                conn.sendall(b"\x05\x02")
                _, ulen = self.recv(conn, 2)
                user = self.recv(conn, ulen).decode()
                plen = self.recv(conn, 1)[0]
                password = self.recv(conn, plen).decode()
                ok = (user, password) == self.auth
                conn.sendall(b"\x01" + (b"\x00" if ok else b"\x01"))
                if not ok:
                    return
            else:
                conn.sendall(b"\x05\x00")
            _, _, _, atyp = self.recv(conn, 4)
            if atyp == 1:
                host = socket.inet_ntoa(self.recv(conn, 4))
            elif atyp == 3:
                host = self.recv(conn, self.recv(conn, 1)[0]).decode()
            else:
                return
            port = int.from_bytes(self.recv(conn, 2), "big")
            self.seen.append((atyp, host, port))
            target = self.routes.get((host, port))
            if not target:
                conn.sendall(b"\x05\x04\x00\x01" + b"\0" * 6)
                return
            upstream = socket.create_connection(target)
            conn.sendall(b"\x05\x00\x00\x01" + b"\0" * 6)
            socks = [conn, upstream]
            while True:
                readable, _, _ = select.select(socks, [], [], 5)
                if not readable:
                    return
                for s in readable:
                    data = s.recv(65536)
                    if not data:
                        return
                    (upstream if s is conn else conn).sendall(data)
        except (ConnectionError, OSError):
            pass
        finally:
            conn.close()


@pytest.fixture
def upstream():
    srv = Upstream()
    yield srv
    srv.shutdown()


@pytest.fixture(autouse=True)
def reset_net(monkeypatch):
    yield
    net.configure(None)


def get(url_base, path="/api/get", **params):
    monkey_url = lyrics.LRCLIB_URL
    lyrics.LRCLIB_URL = url_base
    try:
        return lyrics._http_json(path, params, timeout=5, retries=1)
    finally:
        lyrics.LRCLIB_URL = monkey_url


# ---- SOCKS5 -------------------------------------------------------------------------------------
def test_socks5h_sends_the_host_name_to_the_proxy(upstream):
    proxy = FakeSocks5({("lrclib.test", 8080): ("127.0.0.1", upstream.port)})
    assert net.configure(f"socks5h://127.0.0.1:{proxy.port}") is None
    assert get("http://lrclib.test:8080", a="1")["path"].startswith("/api/get?a=1")
    assert proxy.seen == [(3, "lrclib.test", 8080)]            # atyp 3 = domain name: DNS happens at the proxy


def test_plain_socks5_resolves_locally(upstream):
    proxy = FakeSocks5({("203.0.113.9", 8080): ("127.0.0.1", upstream.port)})
    net.configure(f"socks5://127.0.0.1:{proxy.port}")
    assert get("http://203.0.113.9:8080")["host"] == "203.0.113.9:8080"
    assert proxy.seen[0][0] == 1                                # an IP address, atyp 1
    with pytest.raises(OSError):                                # a made-up name can't be resolved here
        get("http://lrclib.test:8080")
    assert len(proxy.seen) == 1


def test_socks5_username_and_password(upstream):
    proxy = FakeSocks5({("lrclib.test", 80): ("127.0.0.1", upstream.port)}, auth=("vai", "s3cr:et@"))
    net.configure(f"socks5h://vai:s3cr%3Aet%40@127.0.0.1:{proxy.port}")
    assert get("http://lrclib.test")["path"].startswith("/api/get")
    net.configure(f"socks5h://vai:wrong@127.0.0.1:{proxy.port}")
    with pytest.raises(OSError):
        get("http://lrclib.test")


def test_proxy_down_is_an_error_not_a_direct_connection(upstream):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    dead = s.getsockname()[1]
    s.close()
    net.configure(f"socks5h://127.0.0.1:{dead}")
    with pytest.raises(OSError):
        get("http://lrclib.test")


def test_local_mirror_is_never_proxied(upstream):
    proxy = FakeSocks5({})
    net.configure(f"socks5h://127.0.0.1:{proxy.port}")
    assert get(f"http://127.0.0.1:{upstream.port}")["path"].startswith("/api/get")
    assert proxy.seen == []


@pytest.mark.skipif(not shutil.which("openssl"), reason="needs openssl to make a test certificate")
def test_https_through_socks5(tmp_path, monkeypatch):
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                    "-keyout", str(key), "-out", str(cert), "-subj", "/CN=lrclib.test",
                    "-addext", "subjectAltName=DNS:lrclib.test"], check=True, capture_output=True)
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))               # trust our throw-away certificate
    srv = Upstream(tls=(str(cert), str(key)))
    try:
        proxy = FakeSocks5({("lrclib.test", 443): ("127.0.0.1", srv.port)})
        net.configure(f"socks5h://127.0.0.1:{proxy.port}")
        assert get("https://lrclib.test", x="y")["path"].startswith("/api/get?x=y")
        assert proxy.seen == [(3, "lrclib.test", 443)]
    finally:
        srv.shutdown()


# ---- HTTP proxy ---------------------------------------------------------------------------------
def test_http_proxy_with_credentials(upstream):
    seen = {}

    class P(BaseHTTPRequestHandler):
        def do_GET(self):
            seen["url"], seen["auth"] = self.path, self.headers.get("Proxy-Authorization")
            with net._direct_opener().open(f"http://127.0.0.1:{upstream.port}/api/get") as r:
                body = r.read()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), P)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        net.configure(f"http://vai:pw@127.0.0.1:{srv.server_address[1]}")
        assert get("http://lrclib.test:8080")["path"] == "/api/get"
        assert seen["url"].startswith("http://lrclib.test:8080/api/get")        # absolute-form request line
        import base64
        assert seen["auth"] == "Basic " + base64.b64encode(b"vai:pw").decode()
    finally:
        srv.shutdown()
