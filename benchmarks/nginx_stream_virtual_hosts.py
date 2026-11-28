"""Canonical direct-SNI nginx control for the fixed local VPN benchmark.

This is a benchmark fixture, not a converter for arbitrary Caddy configurations.
nginx 1.28.0 selects stream virtual servers during ssl_preread, allowing the
VPN routes to emit PROXY while the auxiliary origin receives unframed bytes.
"""
import argparse
import json
from pathlib import Path

ROUTES = (
    ('vision.bench.local', '127.0.0.1:19443', True),
    ('xhttp.bench.local', '127.0.0.1:19444', True),
    ('trojan.bench.local', '127.0.0.1:19445', True),
    ('aux.example', '127.0.0.1:19883', False),
)


def ordinary_http_app():
    """Exact idle HTTP fixture; not arbitrary HTTP conversion."""
    return {'servers': {'probe': {'listen': ['127.0.0.1:19992'], 'routes': [
        {'handle': [{'handler': 'static_response', 'body': 'ordinary-control-http'}]}]}}}


def direct_sni_config(config, control_profile='l4-only'):
    """Reject a different workload instead of silently changing its routes."""
    expected = []
    for host, target, proxy in ROUTES:
        handler = {'handler': 'proxy', 'upstreams': [{'dial': [target]}]}
        if proxy:
            handler['proxy_protocol'] = 'v2'
        expected.append({'match': [{'tls': {'sni': [host]}}], 'handle': [handler]})
    expected.append({'handle': [{'handler': 'close'}]})
    try:
        server = config['apps']['layer4']['servers']['vpn']
        valid = (set(config) == {'admin', 'apps'}
                 and control_profile in ('l4-only', 'ordinary-http-admin')
                 and set(config['apps']) == ({'layer4'} if control_profile == 'l4-only' else {'layer4', 'http'})
                 and set(config['apps']['layer4']) == {'servers'}
                 and set(config['apps']['layer4']['servers']) == {'vpn'}
                 and set(server) == {'listen', 'matching_timeout', 'routes'}
                 and config['admin'] == ({'disabled': True} if control_profile == 'l4-only' else {'listen': '127.0.0.1:19991'})
                 and (control_profile == 'l4-only' or config['apps']['http'] == ordinary_http_app())
                 and server['listen'] == ['198.18.10.1:18443']
                 and server['matching_timeout'] == '3s' and server['routes'] == expected)
    except (KeyError, TypeError):
        valid = False
    if not valid:
        raise ValueError('Direct-SNI control requires the exact declared VPN/auxiliary fixture')
    lines = ['master_process off;', 'daemon off;', 'worker_processes 1;',
             'pid /tmp/nginx.pid;', 'error_log /dev/stderr warn;',
             'events { worker_connections 8192; }', 'stream {',
             '    ssl_preread on;', '    proxy_connect_timeout 5s;',
             '    proxy_timeout 180s;', '    proxy_half_close on;',
             '    server {', '        listen 198.18.10.1:18443 default_server;',
             '        proxy_pass 127.0.0.1:1;', '        proxy_protocol off;', '    }']
    for host, target, proxy in ROUTES:
        lines += ['    server {', '        listen 198.18.10.1:18443;',
                  f'        server_name {host};', f'        proxy_pass {target};',
                  '        proxy_protocol ' + ('on' if proxy else 'off') + ';', '    }']
    output = '\n'.join(lines + ['}', ''])
    if control_profile == 'ordinary-http-admin':
        output += ('http { access_log off; client_body_temp_path /tmp/client; proxy_temp_path /tmp/proxy; '
                   'fastcgi_temp_path /tmp/fastcgi; uwsgi_temp_path /tmp/uwsgi; scgi_temp_path /tmp/scgi; '
                   'server { listen 127.0.0.1:19992; location / { return 200 "ordinary-control-http"; } } }\n')
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--caddy-config', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(direct_sni_config(json.loads(args.caddy_config.read_text(encoding='utf-8'))),
                           encoding='utf-8')
