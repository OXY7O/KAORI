import pytest

from scripts.devcontainer.inventory_editor_reviewer_tls import prepare_reviewer_tls


def test_reviewer_tls_has_dedicated_leaf_and_reuses_identity(tmp_path):
    tmp_path.chmod(0o700)
    first = prepare_reviewer_tls(tmp_path)
    assert len(first) == 64
    assert prepare_reviewer_tls(tmp_path) == first
    assert (tmp_path / 'reviewer-tls' / 'tls.key').stat().st_mode & 0o777 == 0o600
    directory = tmp_path / 'reviewer-tls'
    (directory / 'tls.key').unlink()
    with pytest.raises(ValueError, match='incomplete'):
        prepare_reviewer_tls(tmp_path)


def test_reviewer_tls_refuses_insecure_custody(tmp_path):
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError, match='protected'):
        prepare_reviewer_tls(tmp_path)
    assert not (tmp_path / 'reviewer-tls').exists()


def test_local_reviewer_https_requires_exact_leaf_and_origin(tmp_path):
    import http.client
    import re
    import socket
    import ssl
    from threading import Thread
    from urllib.parse import urlencode

    from werkzeug.serving import make_server

    from scripts.devcontainer.inventory_editor_reviewer_confirmation import create_reviewer_confirmation_app
    from scripts.devcontainer.inventory_editor_reviewer_tls import REVIEWER_HOST
    from tests.unit.test_editor_inventory_publish_authority import INTENT

    tmp_path.chmod(0o700)
    prepare_reviewer_tls(tmp_path)
    cert, key = (tmp_path / 'reviewer-tls' / name for name in ('tls.crt', 'tls.key'))
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.minimum_version = ssl.TLSVersion.TLSv1_2
    server_tls.load_cert_chain(cert, key)
    confirmed = []
    app = create_reviewer_confirmation_app(
        resolve=lambda: INTENT,
        authenticate=lambda secret: secret == b'test-only-reviewer-phrase',
        deliver=lambda intent, _: confirmed.append(intent.operation),
    )
    origin = 'https://' + REVIEWER_HOST + ':5444'
    server = make_server('127.0.0.1', 0, app, ssl_context=server_tls)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    pin = ssl.create_default_context(cafile=str(cert))

    def request(method, _path, body='', *, hostname=REVIEWER_HOST, host=REVIEWER_HOST + ':5444', context=pin):
        with socket.create_connection(('127.0.0.1', server.server_port), timeout=3) as raw:
            with context.wrap_socket(raw, server_hostname=hostname) as channel:
                channel.sendall(
                    (
                        f'{method} /confirm HTTP/1.1\r\nHost: {host}\r\nOrigin: {origin}\r\n'
                        'Connection: close\r\nContent-Type: application/x-www-form-urlencoded\r\n'
                        f'Content-Length: {len(body)}\r\n\r\n{body}'
                    ).encode('ascii')
                )
                response = http.client.HTTPResponse(channel)
                response.begin()
                return response.status, response.read()

    try:
        with pytest.raises(ssl.SSLCertVerificationError):
            request('GET', '/', context=ssl.create_default_context())
        with pytest.raises(ssl.SSLCertVerificationError):
            request('GET', '/', hostname='localhost')
        assert request('GET', '/', host='localhost:5443')[0] == 403
        status, page = request('GET', '/')
        assert status == 200
        challenge = re.search(rb'name="challenge" value="([^"]+)"', page)[1].decode()
        body = urlencode({'challenge': challenge, 'reviewer_passphrase': 'test-only-reviewer-phrase'})
        assert request('POST', '/', body)[0] == 200
        assert request('POST', '/', body)[0] == 409
        assert confirmed == [INTENT.operation]
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()
