"""Opt-in, download-only transport for one already trusted Workshop lock entry."""

from collections import defaultdict, deque
from contextlib import closing
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import struct
from time import monotonic

from .remote import MAX_BYTES
from .storage import scope, standalone


BLOCK = 64 * 1024
MAP = 255
PIN = struct.Struct('!4s32s32sI')
TIMEOUT = 2.0
FETCH_TIMEOUT = 30.0
MAX_PEERS = 8
CACHE_BLOCKS = 1024
_NETWORKS = tuple(map(IPv4Network, ('127.0.0.0/8', '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))


def home():
    standalone()
    root = os.getenv('STORY_WORKSHOP_HOME')
    return Path(root) if root else Path.home() / '.local/share/meanwhile/workshop'


def local_ip(value):
    ip = IPv4Address(value)
    if not any(ip in network for network in _NETWORKS):
        raise ValueError('仅支持回环或私有 IPv4 地址')
    return str(ip)


def _peers():
    if scope() is not None:
        return []
    try:
        values = json.loads(os.getenv('STORY_SWARM_PEERS') or '[]')
        if not isinstance(values, list) or len(values) > MAX_PEERS:
            raise ValueError
        peers = []
        for value in values:
            if not isinstance(value, str) or not re.fullmatch(r'[0-9.]+:[1-9][0-9]{0,4}', value):
                raise ValueError
            host, port = value.split(':')
            address = local_ip(host), int(port)
            if address[1] > 65535 or address in peers:
                raise ValueError
            peers.append(address)
        return peers
    except (ValueError, RecursionError):
        raise ValueError('STORY_SWARM_PEERS 应为最多 8 个不同的回环或私网 IPv4:端口组成的 JSON 数组') from None


def configured() -> bool:
    """Check local permission and syntax without touching the network or disk."""
    try:
        return bool(_peers())
    except ValueError:
        return False


def pin(entry):
    if not isinstance(entry, dict) or entry.get('source') == '@local':
        raise ValueError('需要远程发行锁')
    size = entry.get('size')
    hashes = entry.get('release_digest'), entry.get('sha256')
    if (type(size) is not int or not 0 < size <= MAX_BYTES
            or any(not isinstance(h, str) or not re.fullmatch('[0-9a-f]{64}', h) for h in hashes)):
        raise ValueError('缺少有效的发行摘要、原文摘要或大小')
    return PIN.pack(b'MWS1', bytes.fromhex(hashes[0]), bytes.fromhex(hashes[1]), size)


def receive(sock, size, deadline):
    """One frame per direction. Require EOF, even for a correctly sized prefix."""
    data = bytearray()
    while len(data) <= size:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        sock.settimeout(remaining)
        part = sock.recv(size + 1 - len(data))
        if not part:
            if len(data) == size:
                return bytes(data)
            break
        data.extend(part)
    raise ValueError('节点响应长度不符')


def _request(peer, key, index, size, deadline):
    frame = key + bytes([index])
    end = min(deadline, monotonic() + TIMEOUT)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        remaining = end - monotonic()
        if remaining <= 0:
            raise TimeoutError
        sock.settimeout(remaining)
        sock.connect(peer)
        sock.settimeout(max(0, end - monotonic()))
        sock.sendall(frame)
        sock.shutdown(socket.SHUT_WR)
        reply = receive(sock, len(frame) + size, end)
    if not reply.startswith(frame):
        raise ValueError('节点响应与请求不符')
    return reply[len(frame):]


def _discover(peers, key, count, deadline):
    # Maps are untrusted. Keep alternatives separate, never elect one by majority.
    groups = defaultdict(deque)
    for peer in peers:
        try:
            hashes = _request(peer, key, MAP, count * 32, deadline)
        except (OSError, ValueError):
            continue
        groups[hashes].append(peer)
    if not groups:
        raise ValueError('没有获准节点可提供该发行物')
    return groups


def _download(peers, key, index, size, expected, deadline):
    for _ in range(len(peers)):
        peer = peers.popleft()
        try:
            data = _request(peer, key, index, size, deadline)
        except OSError:
            continue
        except ValueError:
            # A missing/truncated block does not rule out other blocks at this peer.
            peers.append(peer)
            continue
        peers.append(peer)
        if sha256(data).digest() == expected:
            return data
    raise ValueError('分块不可用或损坏')


def _assemble(db, peers, key, hashes, size, deadline):
    raw = bytearray()
    for index, offset in enumerate(range(0, size, BLOCK)):
        expected = hashes[index * 32:(index + 1) * 32]
        length = min(BLOCK, size - offset)
        row = db.execute('SELECT raw FROM blocks WHERE sha=?', (expected,)).fetchone()
        if row and isinstance(row[0], bytes) and len(row[0]) == length and sha256(row[0]).digest() == expected:
            raw.extend(row[0])
            continue
        block = _download(peers, key, index, length, expected, deadline)
        # Commit independently so interruption leaves verified blocks for the next attempt.
        with db:
            db.execute('INSERT OR REPLACE INTO blocks VALUES (?, ?)', (expected, block))
            db.execute('DELETE FROM blocks WHERE rowid <= (SELECT rowid FROM blocks '
                       'ORDER BY rowid DESC LIMIT 1 OFFSET ?)', (CACHE_BLOCKS,))
        raw.extend(block)
    return bytes(raw)


def fetch(entry: dict) -> bytes:
    """Fetch exact bytes or raise ValueError. Never resolve a release or install it."""
    peers = _peers()
    if not peers:
        raise ValueError('未授权从节点下载')
    key = pin(entry)
    _, _, expected, size = PIN.unpack(key)
    deadline = monotonic() + FETCH_TIMEOUT
    groups = _discover(peers, key, (size + BLOCK - 1) // BLOCK, deadline)
    try:
        path = home() / 'swarm'
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(path / 'blocks.sqlite', timeout=2)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS blocks (sha BLOB PRIMARY KEY, raw BLOB NOT NULL)')
            for attempt, (hashes, sources) in enumerate(groups.items()):
                # Reserve time for a conflicting map even when the first peer stalls.
                now = monotonic()
                end = now + (deadline - now) / (len(groups) - attempt)
                try:
                    raw = _assemble(db, sources, key, hashes, size, end)
                except ValueError:
                    continue
                if len(raw) == size and sha256(raw).digest() == expected:
                    return raw
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        raise ValueError('无法使用节点分块缓存') from exc
    raise ValueError('节点下载失败，未得到与锁一致的完整包')
