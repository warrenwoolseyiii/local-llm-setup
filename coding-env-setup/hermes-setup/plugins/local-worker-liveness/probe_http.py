"""One direct HTTP exchange; the caller owns the wall clock and process lifetime."""
import http.client
import ipaddress
import json
import re
import socket
import sys
from contextlib import suppress
from urllib.parse import urlsplit

PS_TIMEOUT = 5
WARM_TIMEOUT = 30
COLD_TIMEOUT = 60
MAX_JSON_BYTES = 64 * 1024


def endpoint(base_url):
    if (not isinstance(base_url, str) or not base_url.isascii()
            or any(ord(char) <= 32 or ord(char) == 127 for char in base_url)
            or any(char in base_url for char in '\\@?#')):
        raise ValueError('invalid endpoint')
    parts = urlsplit(base_url)
    if (parts.scheme != 'http' or parts.path not in ('', '/', '/v1', '/v1/')
            or not re.fullmatch(r'(localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?',
                                parts.netloc, re.IGNORECASE) or parts.port == 0):
        raise ValueError('invalid endpoint')
    return parts.hostname, parts.port


def model_id(model):
    # Local Ollama names with optional namespaces and tag. The route snapshot also
    # uses Hermes to reject provider-qualified input before the HTTP helper runs.
    part = r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}'
    return (isinstance(model, str)
            and len(model) <= 512
            and re.fullmatch(fr'{part}(?:/{part})*(?::{part})?', model)
            and 'cloud' not in re.split(r'[/:_.-]', model.lower()))


def _invalid_constant(_value):
    raise ValueError('invalid JSON')


def _connect_loopback(address, timeout, _source_address):
    host, port = address
    if host == 'localhost':
        candidates = ((family, sockaddr[0]) for family, _, _, _, sockaddr in
                      socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP))
    else:
        candidates = ((socket.AF_INET6 if ':' in host else socket.AF_INET, host),)
    last_error = None
    for family, numeric in candidates:
        if family not in (socket.AF_INET, socket.AF_INET6) or not isinstance(numeric, str) or '%' in numeric:
            continue
        ip = ipaddress.ip_address(numeric)
        if not ip.is_loopback or (ip.version == 6) != (family == socket.AF_INET6):
            continue
        # Connect directly to the checked numeric address; create_connection
        # would call getaddrinfo again. Keep the configured HTTP authority.
        target = (str(ip), port, 0, 0) if ip.version == 6 else (str(ip), port)
        sock = None
        try:
            sock = socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
            sock.settimeout(timeout)
            sock.connect(target)
            return sock
        except PermissionError:
            # A policy denial must not be masked by a later address or cleanup failure.
            if sock is not None:
                with suppress(OSError):
                    sock.close()
            raise
        except OSError as exc:
            last_error = exc
            if sock is not None:
                sock.close()
    if last_error is not None:
        raise last_error
    raise ValueError('no loopback address')


def _exchange(operation, model, base_url):
    host, port = endpoint(base_url)
    connection = http.client.HTTPConnection(host, port, timeout=PS_TIMEOUT if operation == 'ps' else COLD_TIMEOUT)
    # http.client's socket factory hook keeps HTTP framing and Host handling unchanged.
    setattr(connection, '_create_connection', _connect_loopback)
    try:
        try:
            connection.connect()
        except ConnectionError:
            return 'UNAVAILABLE', None
        headers = {'Accept-Encoding': 'identity'}
        if operation == 'ps':
            connection.request('GET', '/api/ps', headers=headers)
        else:
            body = json.dumps({'model': model, 'prompt': 'Reply with hello.', 'stream': False,
                               'think': False, 'options': {'num_predict': 4}}).encode('ascii')
            connection.request('POST', '/api/generate', body,
                               {**headers, 'Content-Type': 'application/json'})
        with connection.getresponse() as response:
            if response.status == 503 or (operation == 'generate' and response.status in (500, 502, 504)):
                return 'UNAVAILABLE', None
            if (response.status != 200 or response.headers.get('Content-Encoding', 'identity').lower() != 'identity'
                    or (response.length is not None and response.length > MAX_JSON_BYTES)):
                raise ValueError('invalid HTTP response')
            body = response.read(MAX_JSON_BYTES + 1)
            if len(body) > MAX_JSON_BYTES or response.length not in (None, 0):
                raise ValueError('invalid HTTP body')
        result = json.loads(body, parse_constant=_invalid_constant)
        if not isinstance(result, dict) or 'error' in result:
            raise ValueError('invalid result')
        return None, result
    finally:
        connection.close()


def _loaded(result, model):
    models = result.get('models')
    if not isinstance(models, list):
        raise ValueError('invalid residency')
    loaded = False
    for entry in models:
        if not isinstance(entry, dict):
            raise ValueError('invalid residency')
        names = [entry[key] for key in ('name', 'model') if key in entry]
        if not names or any(not isinstance(name, str) or not name.strip() for name in names):
            raise ValueError('invalid residency')
        loaded = loaded or any(_tagged(name) == _tagged(model) for name in names)
    return 'LOADED' if loaded else 'COLD'


def _tagged(model):
    return model if ':' in model else model + ':latest'


def probe(operation, model, base_url):
    if operation not in ('ps', 'generate') or not model_id(model):
        return 'UNKNOWN'
    try:
        status, result = _exchange(operation, model, base_url)
        if status:
            return status
        if operation == 'ps':
            return _loaded(result, model)
        if result.get('done') is not True or not isinstance(result.get('response'), str):
            return 'UNKNOWN'
        reported = result.get('model')
        if not model_id(reported) or _tagged(reported) != _tagged(model):
            return 'UNKNOWN'
        return 'RESPONSIVE'
    except TimeoutError:
        return 'TIMEOUT'
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        return 'UNKNOWN'


def main():
    try:
        data = json.loads(sys.stdin.buffer.read(2049))
        status = probe(data['operation'], data['model'], data['endpoint'])
    except Exception:
        status = 'UNKNOWN'
    print(status)


if __name__ == '__main__':
    main()
