# Local diagnostics; no network access.
import os, sys, platform, time, faulthandler, traceback
from pathlib import Path
from functools import wraps
_stream = None
_path = None
_owned_fault = False

def start(directory):
    global _stream, _path, _owned_fault
    if _stream is not None: return _path
    try:
        directory = Path(directory) / 'SectorMapStudio' / 'diagnostics'
        directory.mkdir(parents=True, exist_ok=True)
        _path = directory / ('session-' + time.strftime('%Y%m%d-%H%M%S') + '-' + str(os.getpid()) + '.log')
        _stream = open(_path, 'a', encoding='utf-8', buffering=1)
        for old in sorted(directory.glob('session-*.log'), key=lambda p:p.stat().st_mtime, reverse=True)[10:]:
            try: old.unlink()
            except OSError: pass
        if not faulthandler.is_enabled():
            faulthandler.enable(file=_stream, all_threads=True)
            _owned_fault = True
        note('session.start', platform.system(), platform.release(), platform.machine(), sys.version.split()[0])
        note('faulthandler.owned', _owned_fault)
    except Exception:
        pass
    return _path

def note(event, *values):
    try:
        if _stream is not None:
            _stream.write(time.strftime('%Y-%m-%d %H:%M:%S') + ' ' + event + ' ' + ' '.join(str(v) for v in values) + '\n')
            _stream.flush()
    except Exception: pass

def error(event, exc):
    # Do not record exception messages, which may contain project paths or content.
    note(event, type(exc).__name__)
    for frame in traceback.extract_tb(exc.__traceback__):
        note('frame', Path(frame.filename).name, frame.lineno, frame.name)

def traced(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        note(fn.__name__ + '.begin')
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:
            error(fn.__name__ + '.error', exc)
            raise
        note(fn.__name__ + '.end')
        return result
    return wrapped

def stop():
    global _stream, _owned_fault
    if _stream is None: return
    note('session.stop')
    if _owned_fault:
        faulthandler.disable()
        _owned_fault = False
    _stream.close()
    _stream = None
