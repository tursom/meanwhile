"""Foreground, explicitly selected Workshop seeds: python -m workshop.seed --help."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
import socketserver
import sqlite3
from time import monotonic

from . import swarm
from .locks import digest, entries, registries, release_digest
from .remote import Release
from .storage import standalone


def _snapshot(db, profile, lock_id, selected):
    row = db.execute('SELECT data FROM profiles JOIN locks ON current_id=locks.id '
                     'WHERE name=? AND current_id=?', (profile, lock_id)).fetchone()
    if not row or digest(row[0].encode()) != lock_id:
        raise ValueError('当前组合锁不存在、已变化或损坏')
    lock = json.loads(row[0])
    # Portable installs can relay the exact same bytes without the original registry.
    # Ordinary offline combinations, including private drafts, are never seedable.
    sites = {'@peer'} if lock['source'] == '@peer' else registries(lock)
    packages = {p['id']: p for p in entries(lock)}
    if not selected or lock['source'] not in sites:
        raise ValueError('必须明确选择已装远程发行物')
    result = {}
    for entry in packages.values():
        if entry.get('release_digest') not in selected:
            continue
        package = Release.model_validate(entry)
        children = {name: packages[name]['release_digest'] for name in package.requires}
        if entry['source'] not in sites or release_digest(entry, children) != package.release_digest:
            raise ValueError('发行摘要或来源与组合不符')
        key = swarm.pin(entry)
        blob = db.execute('SELECT raw FROM blobs WHERE sha=? AND length(raw)=?',
                          (package.sha256, package.size)).fetchone()
        if not blob or not isinstance(blob[0], bytes) or digest(blob[0]) != package.sha256:
            raise ValueError('所选发行物原文缺失或损坏')
        raw = blob[0]
        blocks = tuple(raw[i:i + swarm.BLOCK] for i in range(0, len(raw), swarm.BLOCK))
        result[key] = (b''.join(sha256(block).digest() for block in blocks), blocks)
    if len(result) != len(selected):
        raise ValueError('请指定当前组合内不重复的完整发行摘要')
    return result


def snapshot(profile, lock_id, selected):
    """Read only current, installed remote blobs. Close the index before listening."""
    uri = (swarm.home() / 'index.sqlite').absolute().as_uri() + '?mode=ro'
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute('BEGIN')
            return _snapshot(db, profile, lock_id, selected)
    except (sqlite3.Error, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError('无法读取已装组合，请核对本机工坊目录及组合锁') from exc


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            frame = swarm.receive(self.request, swarm.PIN.size + 1, monotonic() + swarm.TIMEOUT)
            data = self.server.lookup(frame[:-1], frame[-1])
            if data is not None:
                self.request.settimeout(swarm.TIMEOUT)
                self.request.sendall(frame + data)
        except (OSError, ValueError):
            return


class Seed(socketserver.TCPServer):
    def __init__(self, address, releases, clients=()):
        standalone()
        host, port = address
        host = swarm.local_ip(host)
        self.clients = {swarm.local_ip(ip) for ip in clients}
        if not self.clients:
            if not host.startswith('127.'):
                raise ValueError('局域网做种须用 --allow-client 明确指定客户端 IP')
            self.clients.add('127.0.0.1')
        self.releases = releases
        super().__init__((host, port), _Handler)

    def verify_request(self, request, client_address):
        return client_address[0] in self.clients

    def lookup(self, key, index):
        if key not in self.releases:
            return None
        hashes, blocks = self.releases[key]
        if index == swarm.MAP:
            return hashes
        return blocks[index] if index < len(blocks) else None


def main():
    parser = argparse.ArgumentParser(description='仅做种明确选择的已装远程发行物（明文 TCP）', allow_abbrev=False)
    parser.add_argument('--profile', required=True, help='已装组合名')
    parser.add_argument('--lock-id', required=True, help='组合当前锁的完整摘要')
    parser.add_argument('--release-digest', required=True, action='append', help='仅共享这个发行摘要，可重复指定多个')
    parser.add_argument('--bind', default='127.0.0.1', help='回环或私网 IPv4，默认 127.0.0.1')
    parser.add_argument('--port', required=True, type=int, help='监听端口，0 为自动选择')
    parser.add_argument('--allow-client', action='append', default=[], help='允许的客户端 IPv4，可重复，局域网必填')
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error('端口范围应为 0 到 65535')
    try:
        releases = snapshot(args.profile, args.lock_id, args.release_digest)
        with Seed((args.bind, args.port), releases, args.allow_client) as server:
            host, port = server.server_address
            print(f'{host}:{port} 正在做种 {len(releases)} 个发行物，按 Ctrl+C 停止', flush=True)
            server.serve_forever()
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
