"""Serial CLI calls for one run. The caller owns turn boundaries and tool policy."""

from collections import Counter
from contextlib import ExitStack, suppress
from copy import deepcopy
from io import BytesIO
import os
from pathlib import Path
import selectors
import signal
import stat
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic

from . import telemetry


_USE_FD = os.name == 'posix'


def clean_env(env: dict) -> dict:
    """Strip even stale or unknown evaluation settings before crossing a process boundary."""
    return {k: v for k, v in env.items() if not k.upper().startswith('STORY_EVAL_')}


def _open_trace(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError('unsafe trace file')
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    fd = os.open(path, flags | getattr(os, 'O_BINARY', 0))
    try:
        if not os.path.samestat(info, os.fstat(fd)):
            raise OSError('trace file changed')
        return os.fdopen(fd, 'rb')
    except BaseException:
        os.close(fd)
        raise


class _Capture:
    """Single-use private endpoint. Keep a bounded prefix, draining even after overflow."""

    def __init__(self, stack, env):
        self.writer = self.thread = self.path = None
        self.interrupted = None
        self.done = Event()
        self.buffer = BytesIO()
        if _USE_FD:
            read_fd, write_fd = os.pipe()
            stack.callback(os.close, read_fd)
            self.writer = stack.enter_context(os.fdopen(write_fd, 'wb', buffering=0))
            os.set_blocking(write_fd, False)
            os.set_blocking(read_fd, False)
            self.thread = Thread(target=self._drain, args=(read_fd,))
            self.thread.start()
            stack.callback(self.stop)
            env['STORY_EVAL_FD'] = str(write_fd)
            self.pass_fds = (write_fd,)
        else:
            tmp = stack.enter_context(TemporaryDirectory(ignore_cleanup_errors=True))
            self.path = Path(tmp).resolve() / 'events.jsonl'
            env['STORY_EVAL_TRACE'] = str(self.path)
            self.pass_fds = ()

    def _drain(self, fd):
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(fd, selectors.EVENT_READ)
                while True:
                    if not selector.select(0.05):
                        if self.done.is_set() and not selector.select(0):  # Inherited writer.
                            self.interrupted = 'read_error'
                            return
                        continue
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        return
                    space = telemetry.MAX_TRACE - self.buffer.tell()
                    self.buffer.write(chunk[:space])
                    if len(chunk) > space:
                        self.interrupted = 'trace_limit'
                        if self.done.is_set():
                            return
        except OSError:
            self.interrupted = 'read_error'

    def stop(self):
        if self.writer:
            self.writer.close()
            self.done.set()
            self.thread.join()

    def collect(self, *identity):
        if self.path is not None:
            try:
                with _open_trace(self.path) as stream:
                    return telemetry.collect(stream, *identity)
            except FileNotFoundError:
                return telemetry.collect(None, *identity)
            except OSError:
                return telemetry.collect(None, *identity, interrupted='unavailable')
        self.stop()
        self.buffer.seek(0)
        return telemetry.collect(self.buffer, *identity, interrupted=self.interrupted)


def _communicate(proc, stdin, timeout):
    try:
        out, err = proc.communicate(stdin, timeout=timeout)
        return out, err, False
    except subprocess.TimeoutExpired:
        if os.name == 'posix':
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
        out, err = proc.communicate()
        return out, err, True


class Runner:
    def __init__(self, run_id: str, binary: Path, cwd: Path, env: dict):
        telemetry.check_run_id(run_id)
        self.run_id = run_id
        self.binary = binary.absolute()
        self.cwd = cwd.absolute()
        self.env = clean_env(env)
        self.events: list[dict] = []
        self._sequences = Counter()
        self._calls = Counter()
        self._incomplete = set()
        self._pending = {}

    def emit(self, event: str, data: dict, *, turn_index=None, call_index=None,
             source='runner') -> dict:
        if source not in ('runner', 'observer'):
            raise ValueError('CLI events require a shard')
        key = (turn_index, call_index, source)
        row = dict(schema=telemetry.SCHEMA, run_id=self.run_id, source=source, event=event,
                   turn_index=turn_index, call_index=call_index, sequence=self._sequences[key],
                   data=data, offset=len(self.events))
        telemetry.validate_event(row, merged=True)
        self.events.append(deepcopy(row))
        self._sequences[key] += 1
        if event.startswith('telemetry.'):
            self._incomplete.add(turn_index)
        return row

    def complete(self, turn_index: int) -> bool:
        return turn_index not in self._incomplete

    def observe_call(self, turn_index, event, data):
        """Attach external observations to the returned call, before delivery."""
        return self.emit(event, data, source='observer', turn_index=turn_index,
                         call_index=self._pending[turn_index])

    def delivered(self, turn_index: int, chars: int):
        if turn_index not in self._pending:
            raise ValueError('no undelivered call')
        row = self.emit('tool.delivered', {'chars': chars}, turn_index=turn_index,
                        call_index=self._pending[turn_index])
        del self._pending[turn_index]
        return row

    def invoke(self, turn_index: int, args: list[str], *, stdin='', timeout=20,
               public_argv=None) -> subprocess.CompletedProcess[str]:
        if (type(turn_index) is not int or turn_index < 0
                or type(args) is not list or any(type(a) is not str or '\0' in a for a in args)
                or type(stdin) is not str or type(timeout) not in (int, float)
                or not 0 < timeout <= 86400):
            raise ValueError('invalid invocation')
        for arg in args:
            flag = arg.partition('=')[0].lstrip('-').lower().replace('_', '-')
            if (arg.startswith('-') and (flag.startswith(('story-eval-', 'eval-'))
                                         or flag in ('url', 'token', 'user', 'identity'))
                    or '=' in arg and flag.startswith('story-eval-')):
                raise ValueError('reserved CLI option')
        raw = stdin.encode('utf-8')
        argv = ['<arg>'] * len(args) if public_argv is None else public_argv
        call = self._calls[turn_index]
        scope = dict(turn_index=turn_index, call_index=call)
        self.emit('cli.invoked', dict(argv=argv, stdin_chars=len(stdin)), **scope)
        self._calls[turn_index] += 1
        self._pending.pop(turn_index, None)
        command = [str(self.binary), *args]
        env = clean_env(self.env)
        started = monotonic()
        with ExitStack() as stack:
            try:
                capture = _Capture(stack, env)
            except (OSError, RuntimeError):
                capture = None
            else:
                env.update(STORY_EVAL_RUN_ID=self.run_id, STORY_EVAL_TURN=str(turn_index),
                           STORY_EVAL_CALL=str(call))
            try:
                proc = stack.enter_context(subprocess.Popen(
                    command, cwd=self.cwd, env=env, close_fds=True, shell=False,
                    pass_fds=capture.pass_fds if capture else (), start_new_session=os.name == 'posix',
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
            except OSError:
                # No CLI started: do not invent a missing shard or a CLI diagnostic.
                proc = None
                out, err, timed_out = b'', b'', False
            else:
                if capture and capture.writer:
                    capture.writer.close()
                out, err, timed_out = _communicate(proc, raw, timeout)
            elapsed = round((monotonic() - started) * 1000)
            if proc is None:
                shard = telemetry.Shard()
            else:
                identity = (self.run_id, turn_index, call, proc.returncode)
                shard = (capture.collect(*identity) if capture else
                         telemetry.collect(None, *identity, interrupted='unavailable'))

        for row in shard.events:
            self.events.append({**row, 'offset': len(self.events)})
        for warning, data in shard.warnings:
            self.emit(warning, data, **scope)
        if proc is None or timed_out:
            self._incomplete.add(turn_index)
            status, code = (124, 'TIMEOUT') if timed_out else (125, 'IO_ERROR')
        else:
            status = proc.returncode
            code = None
            if status < 0:
                code = 'SIGNAL'
            elif status:
                code = (shard.finished or {}).get('error_code', 'CLI_ERROR')
        stdout, stderr = out.decode('utf-8', 'replace'), err.decode('utf-8', 'replace')
        self.emit('cli.returned', dict(exit=status if status >= 0 else None, error_code=code,
                                       elapsed_ms=elapsed, stdout_chars=len(stdout),
                                       stderr_chars=len(stderr)), **scope)
        self._pending[turn_index] = call
        return subprocess.CompletedProcess(command, status, stdout, stderr)
