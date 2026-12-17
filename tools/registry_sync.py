"""Administrator relay for two explicitly pinned registries. See registry/SYNC.md."""
import argparse
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import time
from pathlib import Path

if __name__ == '__main__' and not __package__:
    from launch import as_module
    as_module(__file__)

from registry.backend.policy import unique
from registry.backend.policy_ir import canonical, check
from registry.backend.sync_protocol import TTL, Delivery, Intent, Offer, Route, Ticket
from workshop.attest import validate


class Failed(Exception):
    pass


class Site:
    def __init__(self, name, config, loopback):
        check(re.fullmatch('[A-Z][A-Z0-9_]{0,31}', name), 'alias')
        entry = config[name]
        check(entry.keys() == {'site_id', 'host', 'ip', 'port'}, 'site')
        self.id = entry['site_id']
        self.host, self.port = entry['host'], entry['port']
        check(type(self.port) is int and 1 <= self.port <= 65535, 'port')
        check(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}', self.host), 'host')
        self.ip = ipaddress.IPv4Address(entry['ip'])
        self.local = loopback and self.host == str(self.ip) == '127.0.0.1'
        check(self.local or (self.ip.is_global and not self.ip.is_multicast and not self.ip.is_reserved), 'ip')
        self.token = os.environ['REGISTRY_SYNC_TOKEN_' + name]
        check(re.fullmatch('[!-~]+', self.token), 'token')

    def call(self, action=None, body=None):
        path = '/v1/admin/sync/' + action if action else '/v1/info'
        headers = {'Accept': 'application/json'}
        if action:
            headers.update({'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.token})
        # No proxy, cookie jar, resolver lookups, redirects or remote-provided paths.
        conn = http.client.HTTPConnection(self.host, self.port, timeout=30)
        conn.auto_open = False
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            conn.sock = sock
            sock.settimeout(30)
            sock.connect((str(self.ip), self.port))
            if not self.local:
                conn.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=self.host)
            conn.request('POST' if action else 'GET', path, canonical(body) if action else None, headers)
            response = conn.getresponse()
            if response.status != 200 or response.headers.get_content_type() != 'application/json':
                raise Failed(f'{path}: HTTP {response.status}')
            limit = (14 if action == 'export' else 4) << 20
            data = response.read(limit + 1)
            check(len(data) <= limit, 'response')
            return json.loads(data.decode(), object_pairs_hook=unique)
        finally:
            conn.close()


def relay(source, target, route, confirm=None):
    check(source.id != target.id and source.token != target.token, 'separate sites and credentials required')
    for site in (source, target):
        info = site.call()
        check(info['site_id'] == site.id and info['private'] is False, 'site identity')
    intent = Intent.model_validate(target.call('intent', route.model_dump()))
    check(intent.route == route, 'unexpected route')
    out = source.call('offer', intent.model_dump())
    report = {'route': route.model_dump(), 'source_revision': out['revision'], 'sync_out': out['sync_out']}
    if out['offer'] is None:
        if confirm:
            raise Failed('sync_out denied')
        return dict(report, blocked=True)
    offer = Offer.model_validate(out['offer'])
    check(offer.intent == intent, 'unexpected offer')
    for item in offer.items:
        validate(item.attestations, item.model_dump())
    plan = target.call('preview', offer.model_dump())
    report.update(target_revision=plan['revision'], items=plan['items'], blocked=plan['blocked'])
    code = f"{route.expires}.{plan['confirm']}"
    if not confirm:
        if not plan['blocked'] and any(i['status'] in ('publish', 'review') for i in plan['items']):
            report['confirm'] = code
        return report
    if code != confirm or plan['blocked']:
        raise Failed('plan changed or denied; preview again')
    request = {'offer': offer.model_dump(), 'confirm': plan['confirm']}
    grants = target.call('confirm', request)['grants']
    expected = [n for n, i in enumerate(plan['items']) if i['status'] in ('publish', 'review')]
    check(expected and [g['index'] for g in grants] == expected, 'grant mismatch')
    results = []
    for grant in grants:
        ticket = Ticket(offer=offer, confirm=plan['confirm'], **grant)
        delivery = Delivery(ticket=ticket, **source.call('export', ticket.model_dump()))
        check(ticket.index < len(offer.items) and delivery.intact(), 'delivery mismatch')
        result = target.call('import', delivery.model_dump())
        results.append({key: result[key] for key in ('submission_id', 'status', 'url')})
    return {'route': route.model_dump(), 'results': results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for arg in ('source', 'target', 'namespace', 'id', 'version'):
        parser.add_argument(arg)
    parser.add_argument('--online', action='store_true', required=True)
    parser.add_argument('--allow-loopback', action='store_true', help='allow HTTP to pinned 127.0.0.1 for tests')
    parser.add_argument('--confirm', help='exact expires.digest from a previous preview')
    args = parser.parse_args(argv)
    try:
        config = json.loads(os.environ['REGISTRY_SYNC_SITES'], object_pairs_hook=unique)
        source, target = [Site(name, config, args.allow_loopback) for name in (args.source, args.target)]
        expires = int(time.time()) + TTL - 15
        if args.confirm is not None:
            check(re.fullmatch(r'[0-9]{10}\.[0-9a-f]{64}', args.confirm), 'confirmation')
            expires = int(args.confirm.split('.')[0])
            check(0 < expires - int(time.time()) <= TTL, 'expiry')
        route = Route(source=source.id, target=target.id, namespace=args.namespace,
                      id=args.id, version=args.version, expires=expires)
        print(json.dumps(relay(source, target, route, args.confirm), indent=2))
    except Failed as exc:
        parser.exit(1, f'{exc}; check both sites before retrying\n')
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError, OSError, http.client.HTTPException):
        parser.exit(1, 'invalid configuration, confirmation, connection or response; check both sites before retrying\n')


if __name__ == '__main__':
    main()
