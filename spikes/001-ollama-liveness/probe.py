"""One ordinary loopback Ollama generation; no dispatch or admission hooks."""
import argparse
import asyncio
import importlib.util
import ipaddress
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

import httpx


PS_TIMEOUT = 5
MAX_JSON_BYTES = 64 * 1024
EXIT_CODES = {'RESPONSIVE': 0, 'TIMEOUT': 2, 'UNKNOWN': 3}


def read_default_config():
    helper = (Path(__file__).resolve().parents[2] / 'coding-env-setup'
              / 'hermes-setup' / 'worker_profile.py')
    spec = importlib.util.spec_from_file_location('liveness_worker_profile', helper)
    if spec is None or spec.loader is None:
        raise ValueError('worker configuration helper unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.read_worker_model()


def loopback_origin(base_url):
    if (not isinstance(base_url, str) or not base_url.isascii()
            or any(ord(char) <= 32 or ord(char) == 127 for char in base_url)
            or any(char in base_url for char in '\\@?#')):
        raise ValueError('invalid endpoint')
    parts = urlsplit(base_url)
    authority = re.fullmatch(r'(\[[0-9a-fA-F:]+\]|[a-zA-Z0-9.]+)(?::[0-9]+)?',
                             parts.netloc)
    if parts.scheme != 'http' or parts.path not in ('', '/', '/v1', '/v1/') or not authority:
        raise ValueError('invalid endpoint')
    host = authority[1].lower()
    if host != 'localhost' and not ipaddress.ip_address(host.strip('[]')).is_loopback:
        raise ValueError('invalid endpoint')
    port = parts.port
    if port == 0:
        raise ValueError('invalid endpoint')
    return f'http://{host}' if port is None else f'http://{host}:{port}'


def status(decision, *, loaded=None, timeout_seconds=None, elapsed_seconds=None, reason=None):
    result = dict(decision=decision, loaded=loaded, timeout_seconds=timeout_seconds,
                  elapsed_seconds=elapsed_seconds)
    if reason is not None:
        result['reason'] = reason
    return result


def invalid_json_constant(_value):
    raise ValueError('invalid JSON constant')


async def json_request(client, method, url, **kwargs):
    async with client.stream(method, url, **kwargs) as response:
        # Refuse compressed payloads so the size cap does not depend on a decoder.
        encoding = response.headers.get('content-encoding', 'identity').lower()
        if response.status_code != 200 or encoding != 'identity':
            raise ValueError('unexpected HTTP response')
        data = bytearray()
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > MAX_JSON_BYTES:
                raise ValueError('response too large')
            data.extend(chunk)
        payload = json.loads(data, parse_constant=invalid_json_constant)
        if not isinstance(payload, dict):
            raise ValueError('expected JSON object')
        return payload


def target_loaded(payload, target):
    models = payload.get('models')
    if not isinstance(models, list):
        raise ValueError('invalid models list')
    loaded = False
    for model in models:
        if not isinstance(model, dict):
            raise ValueError('invalid model entry')
        names = [model[key] for key in ('name', 'model') if key in model]
        if not names or any(not isinstance(name, str) or not name.strip() for name in names):
            raise ValueError('invalid model name')
        loaded = loaded or target in names
    return loaded


def model_with_default_tag(name):
    # Compare generation responses only; a colon before the last slash may be a port.
    return name if ':' in name.rsplit('/', 1)[-1] else f'{name}:latest'


async def check_liveness(model, base_url, *, transport=None, clock=time.monotonic,
                         loaded_timeout=30, cold_timeout=60):
    try:
        if not isinstance(model, str) or not model.strip():
            raise ValueError('missing model')
        origin = loopback_origin(base_url)
    except ValueError:
        return status('UNKNOWN', reason='invalid_configuration')

    async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
                                 timeout=None, headers={'Accept-Encoding': 'identity'}) as client:
        try:
            async with asyncio.timeout(PS_TIMEOUT):
                loaded = target_loaded(await json_request(client, 'GET', origin + '/api/ps'), model)
        except TimeoutError:
            return status('UNKNOWN', reason='residency_timeout')
        except (httpx.HTTPError, ValueError, RecursionError):
            return status('UNKNOWN', reason='residency_unavailable')

        budget = loaded_timeout if loaded else cold_timeout
        body = {'model': model, 'prompt': 'Reply with hello.', 'stream': False,
                'think': False, 'options': {'num_predict': 4}}
        started = clock()
        try:
            async with asyncio.timeout(budget):
                result = await json_request(client, 'POST', origin + '/api/generate', json=body)
                if ('error' in result or result.get('done') is not True
                        or not isinstance(result.get('response'), str)):
                    raise ValueError('invalid generation result')
                if 'model' in result:
                    reported = result['model']
                    if (not isinstance(reported, str) or not reported.strip()
                            or model_with_default_tag(reported) != model_with_default_tag(model)):
                        raise ValueError('invalid generation model')
        except TimeoutError:
            decision, reason = 'TIMEOUT', 'slow_or_unavailable'
        except (httpx.HTTPError, ValueError, RecursionError):
            decision, reason = 'UNKNOWN', 'generation_unavailable'
        else:
            decision, reason = 'RESPONSIVE', None
        return status(decision, loaded=loaded, timeout_seconds=budget,
                      elapsed_seconds=round(clock() - started, 6), reason=reason)


class ProbeArguments(argparse.ArgumentParser):
    def error(self, message):
        # argparse's message can include untrusted argument values.
        raise ValueError('invalid arguments')


async def run_cli(argv=None, *, transport=None, clock=None):
    parser = ProbeArguments(description=__doc__, allow_abbrev=False)
    parser.add_argument('--model', help='exact Ollama model (requires --base-url)')
    parser.add_argument('--base-url', help='loopback HTTP origin or /v1 URL (requires --model)')
    try:
        args = parser.parse_args(argv)
        model, base_url = args.model, args.base_url
        if (model is None) != (base_url is None):
            raise ValueError('overrides must be paired')
    except ValueError:
        result = status('UNKNOWN', reason='invalid_arguments')
    else:
        try:
            if model is None:
                config = read_default_config()
                if not isinstance(config, dict) or config.get('provider') != 'custom':
                    raise ValueError('unsupported configuration')
                model, base_url = config.get('default'), config.get('base_url')
        except Exception:
            # The helper and its subprocess output are outside the status contract.
            result = status('UNKNOWN', reason='worker_configuration_unavailable')
        else:
            result = await check_liveness(model, base_url, transport=transport,
                                          clock=time.monotonic if clock is None else clock)
    print(json.dumps(result))
    return EXIT_CODES[result['decision']]


if __name__ == '__main__':
    raise SystemExit(asyncio.run(run_cli()))
