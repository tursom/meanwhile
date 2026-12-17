"""Offline Workshop signing CLI. See workshop/KEYS.md."""

import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import warnings

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

if __name__ == '__main__' and not __package__:
    from launch import as_module
    as_module(__file__)

from workshop.attest import fingerprint, issue, key_id, load_key, subject, transition, validate, verify


IDENTITY = ('format', 'package_id', 'version', 'provides', 'size', 'sha256', 'license', 'requires')
SHA256 = re.compile('[0-9a-f]{64}')


class Error(Exception):
    """Only fixed, non-sensitive CLI diagnostics may be shown to the caller."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse would echo unexpected arguments (including accidental secrets).
        self.print_usage(sys.stderr)
        self.exit(2, 'Invalid arguments; see --help. Never pass passwords as arguments.\n')


def password(prompt):
    with warnings.catch_warnings():
        # getpass must not fall back to reading a pipe or echoing a password.
        warnings.simplefilter('error', getpass.GetPassWarning)
        return getpass.getpass(prompt).encode('utf-8')


def write_new(path, data):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        if os.name == 'posix' and stat.S_IMODE(os.fstat(fd).st_mode) != 0o600:
            raise Error('Cannot guarantee private file permissions.')
        stream.write(data)
        stream.flush()
        os.fsync(fd)


def generate(path):
    if os.name != 'posix':
        raise Error('Key generation requires a POSIX filesystem with private permissions.')
    if os.path.lexists(path):
        raise Error('Output already exists.')
    secret = password('New passphrase: ')
    if len(secret.decode('utf-8').strip()) < 12:
        raise Error('Use a strong passphrase of at least 12 characters.')
    if secret != password('Confirm passphrase: '):
        raise Error('Passphrases do not match.')
    key = Ed25519PrivateKey.generate()
    data = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.BestAvailableEncryption(secret))
    write_new(path, data)
    print(key_id(key))


def unlock(path, role='Signing'):
    info = path.lstat()
    unsafe_mode = os.name == 'posix' and (info.st_uid != os.geteuid() or info.st_mode & 0o077)
    if not stat.S_ISREG(info.st_mode) or unsafe_mode:
        raise Error('Use a private regular key file owned by you (mode 0600).')
    secret = password(f'{role} passphrase: ')
    if not secret:
        raise Error('Empty passphrase.')
    try:
        return load_key(path, secret)
    except ValueError:
        raise Error('Cannot unlock the encrypted Ed25519 key.') from None


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Error('Duplicate JSON field.')
    return result


def read_json(path):
    def invalid_constant(value):
        raise Error('Non-finite JSON number.')

    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_fields,
                      parse_constant=invalid_constant)


def save_json(path, data):
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
    write_new(path, (text + '\n').encode('utf-8'))


def checked_release(args):
    doc = read_json(args.release)
    if isinstance(doc, dict) and 'release' in doc and 'release_digest' not in doc:
        doc = doc['release']
    if (not isinstance(doc, dict) or not set(IDENTITY).issubset(doc)
            or doc['format'] != 'meanwhile.release/2' or not isinstance(doc['provides'], list)
            or not isinstance(doc['license'], str) or type(doc['size']) is not int or doc['size'] <= 0
            or not isinstance(doc['requires'], dict)
            or not all(isinstance(v, str) and SHA256.fullmatch(v) for v in doc['requires'].values())):
        raise Error('Expected the release document from publish/preview with pinned dependency digests.')
    if fingerprint({k: doc[k] for k in IDENTITY}) != doc.get('release_digest'):
        raise Error('Release digest mismatch.')
    with args.original.open('rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_size != doc['size']
                or hashlib.file_digest(stream, 'sha256').hexdigest() != doc['sha256']):
            raise Error('Original file size or SHA-256 mismatch.')
    return doc


def sign(args):
    if args.issuer == '':
        raise Error('Explicit issuer must not be empty.')
    doc = checked_release(args)
    payload = {'subject': subject(doc)}
    envelope = issue(unlock(args.key), args.command, payload,
                     issuer=args.issuer, expires_at=args.expires_at)
    verify(envelope)
    save_json(args.out, envelope)
    print(fingerprint(envelope))


def check(args):
    doc = checked_release(args)
    envelopes = []
    for path in args.files:
        item = read_json(path)
        envelopes.extend(item if isinstance(item, list) else [item])
    if not envelopes or not all(isinstance(item, dict) for item in envelopes):
        raise Error('Expected signed JSON objects or a list of them.')
    statements = validate(envelopes, doc)
    if not any(s['type'] in ('release', 'authorship') for s in statements):
        raise Error('No release or authorship statement for this document.')
    if args.out:
        save_json(args.out, envelopes)
    print(json.dumps({'subject': subject(doc), 'trust_checked': False, 'verified': [
        {k: s[k] for k in ('type', 'key_id', 'issuer', 'issued_at', 'expires_at')}
        for s in statements]}))


def change(args):
    history = read_json(args.history) if args.history else []
    if not isinstance(history, list) or not all(isinstance(e, dict) for e in history):
        raise Error('History must be a JSON list of events.')
    if args.command == 'recover':
        keys = [unlock(path, f'Recovery {i}') for i, path in enumerate(args.recovery_key, 1)]
    else:
        keys = [unlock(args.key, 'Current primary')]
    if args.command in ('rotate', 'recover'):
        keys.append(unlock(args.new_key, 'New primary'))
        payload = {'new_key': key_id(keys[-1])}
    elif args.command == 'policy':
        payload = {'keys': args.member, 'threshold': args.threshold}
    elif args.command == 'delegate':
        payload = {'delegate': args.delegate, 'package_id': args.package_id, 'until': args.until}
    else:
        payload = {'target': args.target}
    updated = transition(history, keys, args.kind, payload)
    save_json(args.out, updated)
    print(fingerprint(updated[-1]))


def show_fingerprint(args):
    item = read_json(args.file)
    if args.index is not None:
        if not isinstance(item, list) or not 0 <= args.index < len(item):
            raise Error('Expected a valid zero-based history index.')
        item = item[args.index]
    if not isinstance(item, dict):
        raise Error('Expected one JSON object; use --index to select a history event.')
    print(fingerprint(item))


def parser():
    root = Parser(description=__doc__, allow_abbrev=False)
    commands = root.add_subparsers(dest='command', required=True)

    def command(name, help_text, run):
        p = commands.add_parser(name, help=help_text, allow_abbrev=False)
        p.set_defaults(run=run)
        return p

    p = command('generate', 'create a new encrypted private key and print its public ID',
                lambda a: generate(a.path))
    p.add_argument('path', type=Path)
    p = command('key-id', 'show the public ID of a private key', lambda a: print(key_id(unlock(a.path))))
    p.add_argument('path', type=Path)
    p = command('fingerprint', 'hash one signed object or history event (not verification)', show_fingerprint)
    p.add_argument('file', type=Path)
    p.add_argument('--index', type=int, help='zero-based index in a JSON list')

    for name in ('release', 'authorship', 'verify'):
        checking = name == 'verify'
        p = command(name, 'validate and optionally bundle attestations' if checking else f'sign {name}',
                    check if checking else sign)
        p.add_argument('--release', type=Path, required=True, help='preview JSON or its release object')
        p.add_argument('--original', type=Path, required=True, help='original package.yaml')
        p.add_argument('-o', '--out', type=Path, required=not checking, help='new JSON file')
        if checking:
            p.add_argument('files', type=Path, nargs='+', help='history lists and signed objects')
        else:
            p.add_argument('--key', type=Path, required=True)
            p.add_argument('--issuer', help='initial primary public ID (default: signing public ID)')
            p.add_argument('--expires-at', type=int, help='Unix seconds')

    for name, kind in [('rotate', 'rotation'), ('policy', 'recovery_policy'), ('recover', 'recovery'),
                       ('delegate', 'delegation'), ('revoke', 'revocation')]:
        p = command(name, f'append a {kind} event', change)
        p.set_defaults(kind=kind)
        p.add_argument('-o', '--out', required=True, type=Path, help='new full history JSON file')
        chain = p.add_mutually_exclusive_group(required=True)
        chain.add_argument('--history', type=Path, help='previous full history JSON file')
        if name == 'recover':
            p.add_argument('--recovery-key', required=True, action='append', type=Path,
                           help='private key file; repeat for each recovery signer')
        else:
            chain.add_argument('--init', action='store_true', help='start from empty history')
            p.add_argument('--key', required=True, type=Path, help='current primary private key file')
        if name in ('rotate', 'recover'):
            p.add_argument('--new-key', required=True, type=Path, help='new primary private key file')
        elif name == 'policy':
            p.add_argument('--member', action='append', required=True, help='recovery public ID; repeat')
            p.add_argument('--threshold', type=int, required=True)
        elif name == 'delegate':
            p.add_argument('--delegate', required=True, help='delegate public ID')
            p.add_argument('--package-id', required=True, help='package UUID')
            p.add_argument('--until', required=True, type=int, help='Unix seconds')
        else:
            p.add_argument('--target', required=True, help='signature or delegation fingerprint')
    return root


def main():
    args = parser().parse_args()
    try:
        args.run(args)
        return 0
    except Error as exc:
        print(exc, file=sys.stderr)
    except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
        print('Cancelled or no secure terminal available.', file=sys.stderr)
    except FileExistsError:
        print('Output already exists.', file=sys.stderr)
    except OSError:
        print('File or terminal I/O failed.', file=sys.stderr)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        print('Invalid input, signature or authorization history.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
