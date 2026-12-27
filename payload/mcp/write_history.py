"""Before-images for MCP writes. Store outside the vault; restore only unchanged effects.

Run as CLI: python write_history.py --vault PATH --operation ID [--apply]
Without --apply this prints a metadata-only rollback plan. Never truncates history.
"""
import argparse
from contextlib import contextmanager
import contextvars
import functools
import hashlib
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from zipfile import BadZipFile, ZipFile

_ACTIVE = contextvars.ContextVar('obsidian_write_history', default=None)
_NEXT_OP_ID = contextvars.ContextVar('obsidian_write_history_next_op', default=None)
_RECOVERY_FILE = 'undo-recovery.zip'
_RECEIPT_FILE = 'undo_receipt.json'


@contextmanager
def preallocate_operation(operation_id):
    """Bind a caller-persisted 32-hex operation ID to the next tracked write."""
    if not isinstance(operation_id, str) or len(operation_id) != 32 or any(c not in '0123456789abcdef' for c in operation_id):
        raise ValueError('invalid preallocated operation id')
    token = _NEXT_OP_ID.set(operation_id)
    try:
        yield operation_id
    finally:
        _NEXT_OP_ID.reset(token)


class UndoError(OSError):
    def __init__(self, message, *, state_restored):
        super().__init__(message)
        self.state_restored = state_restored


def digest(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


def _bytes(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _atomic_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.undo-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _vault_ops_module():
    mod = sys.modules.get('payload.mcp.vault_ops') or sys.modules.get('vault_ops')
    if mod is not None:
        return mod
    import vault_ops as V
    return V


def history_base(vault, lock_path=None):
    # Use the SAME stable owner as vault_ops._lock_path, independent of TEMP.
    if lock_path is None:
        lock_path = _vault_ops_module()._lock_path
    key = hashlib.sha256(str(vault.resolve()).casefold().encode()).hexdigest()[:24]
    return lock_path(vault).parent / 'obsidian-undo' / key


def tracked(fn):
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        ops = fn.__globals__
        vault = ops['resolve_vault']().resolve()
        pre_id = _NEXT_OP_ID.get()
        if pre_id is not None:
            _NEXT_OP_ID.set(None)
        op_id = pre_id if pre_id is not None else uuid.uuid4().hex
        state = {'operation': op_id, 'vault': str(vault),
                 'action': fn.__name__, 'entries': []}
        token = _ACTIVE.set((state, ops))
        try:
            result = fn(*args, **kwargs)
            if isinstance(result, dict) and state['entries']:
                result['undo_operation'] = state['operation']
            return result
        finally:
            _ACTIVE.reset(token)
    return wrapped


def before_write(path, intended_bytes):
    """Must run under the caller's existing vault lock, BEFORE the physical effect.

    Do not guess whether a failed write committed. Undo later compares actual
    bytes against the intended effect. A prepare error aborts before that effect.
    """
    active = _ACTIVE.get()
    if active is None:
        return
    state, ops = active
    vault = Path(state['vault']).resolve()
    path = Path(path)
    resolved = path.resolve()
    if not resolved.is_relative_to(vault) or resolved == vault:
        raise ValueError('history path outside vault')
    rel = resolved.relative_to(vault).as_posix()
    previous = _bytes(path)
    base = history_base(vault, ops['_lock_path']) / state['operation']
    base.mkdir(parents=True, exist_ok=True)
    slot = len(state['entries'])
    image = None
    if previous is not None:
        image = f'{slot:04d}.before'
        _atomic_bytes(base / image, previous)
    state['entries'].append({'path': rel, 'before': digest(previous),
                             'after': digest(intended_bytes), 'image': image})
    _atomic_bytes(base / 'manifest.json', json.dumps(state, ensure_ascii=False,
                  sort_keys=True).encode('utf-8'))


def _load_operation(vault, operation, *, max_bytes=None):
    V = _vault_ops_module()
    if len(operation) != 32 or any(c not in '0123456789abcdef' for c in operation):
        raise ValueError('invalid operation id')
    base = history_base(vault) / operation
    manifest = base / 'manifest.json'
    if any(V._linked(path.lstat()) for path in (manifest, base, base.parent)):
        raise ValueError('redirected history entry')
    state = json.loads(manifest.read_text(encoding='utf-8'))
    if Path(state['vault']).resolve() != vault.resolve():
        raise ValueError('history belongs to a different vault')
    # The same file can be changed twice during a move. Validate the full chain.
    grouped = {}
    for e in state['entries']:
        p = V._resolve_in_vault(vault, e['path'])
        if p is None:
            raise ValueError('unsafe history path')
        prev = grouped.get(e['path'])
        if prev and prev['after'] != e['before']:
            raise ValueError('non-contiguous write chain; manual recovery required')
        image_name = e['image']
        if image_name is not None and (Path(image_name).name != image_name or not image_name.endswith('.before')):
            raise ValueError('unsafe before-image path')
        if image_name is not None and V._linked((base / image_name).lstat()):
            raise ValueError('redirected before-image')
        if max_bytes is not None:
            if image_name is not None:
                max_bytes -= (base / image_name).stat().st_size
            if p.exists():
                max_bytes -= p.stat().st_size
            if max_bytes < 0:
                raise ValueError('history preview exceeds read limit')
        image = None if image_name is None else (base / image_name).read_bytes()
        if digest(image) != e['before']:
            raise ValueError('before-image checksum mismatch')
        grouped[e['path']] = {'path':p, 'before':prev['before'] if prev else image,
                               'after':e['after']}
    return base, grouped


def _plan(grouped):
    plan = []
    for rel, e in grouped.items():
        current = digest(_bytes(e['path']))
        first = digest(e['before'])
        if current == first:
            action = 'already_before'
        elif current == e['after']:
            action = 'remove_created' if e['before'] is None else 'restore'
        else:
            raise ValueError(f'file changed after this operation: {rel}; rollback refused')
        plan.append((rel, e, action))
    return plan


def _retry_io(action, *args, **kwargs):
    for delay in (0.025, 0.1):
        try:
            return action(*args, **kwargs)
        except OSError:
            time.sleep(delay)
    return action(*args, **kwargs)


def _check_undo_path(vault, rel, path):
    V = _vault_ops_module()
    if V._resolve_in_vault(vault, rel) != path:
        raise ValueError(f'unsafe undo path: {rel}')


def _prepare_recovery(vault, base, changes):
    """Save the post-mutation bytes outside the vault before changing any file."""
    transaction = uuid.uuid4().hex
    fd, name = tempfile.mkstemp(prefix='.undo-recovery-', suffix='.tmp', dir=base)
    try:
        with os.fdopen(fd, 'w+b') as stream:
            with ZipFile(stream, 'w') as archive:
                for index, (rel, entry) in enumerate(changes):
                    _check_undo_path(vault, rel, entry['path'])
                    current = _bytes(entry['path'])
                    if digest(current) != entry['after']:
                        raise ValueError(f'file changed after preflight: {rel}')
                    if current is not None:
                        archive.writestr(str(index), current)
                archive.writestr('plan.json', json.dumps({
                    'transaction': transaction, 'paths': [rel for rel, _entry in changes],
                }))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, base / _RECOVERY_FILE)
    finally:
        Path(name).unlink(missing_ok=True)
    return transaction


def _restore_file(vault, rel, path, expected, contents):
    _check_undo_path(vault, rel, path)
    current = digest(_bytes(path))
    target = digest(contents)
    if current == target:
        return
    if current != expected:
        raise ValueError(f'file changed during undo: {rel}')
    if contents is None:
        path.unlink()
    else:
        _atomic_bytes(path, contents)
    if digest(_bytes(path)) != target:
        raise OSError(f'undo read-back failed: {rel}')


def _recovery_entries(base, grouped):
    with ZipFile(base / _RECOVERY_FILE) as archive:
        record = json.loads(archive.read('plan.json'))
        receipt = json.loads(_bytes(base / _RECEIPT_FILE) or b'{}')
        if not isinstance(record, dict) or not isinstance(receipt, dict):
            raise ValueError('invalid undo recovery metadata')
        transaction = record.get('transaction')
        if not isinstance(transaction, str) or len(transaction) != 32:
            raise ValueError('invalid undo recovery transaction')
        if receipt.get('verified') is True and receipt.get('transaction') == transaction:
            return None
        paths = record.get('paths')
        if (not isinstance(paths, list) or not paths
                or any(not isinstance(rel, str) or rel not in grouped for rel in paths)
                or len(set(paths)) != len(paths)):
            raise ValueError('invalid undo recovery paths')
        saved = []
        for index, rel in enumerate(paths):
            entry = grouped[rel]
            contents = archive.read(str(index)) if entry['after'] is not None else None
            if digest(contents) != entry['after']:
                raise ValueError(f'undo recovery checksum mismatch: {rel}')
            saved.append((rel, entry, contents))
    return saved


def _recover(vault, base, grouped):
    """Return whether the saved transaction committed, or restore its starting bytes."""
    try:
        saved = _retry_io(_recovery_entries, base, grouped)
    except (BadZipFile, KeyError) as exc:
        raise ValueError('invalid undo recovery archive') from exc
    if saved is None:
        return True
    error = None
    # Restore copies before removing files created by the failed undo.
    for rel, entry, contents in sorted(saved, key=lambda item: item[2] is None):
        try:
            _retry_io(_restore_file, vault, rel, entry['path'], digest(entry['before']), contents)
        except (ValueError, OSError) as exc:
            error = error or exc
    if error is not None:
        raise error
    return False


def _clear_recovery(base):
    try:
        _retry_io((base / _RECOVERY_FILE).unlink, missing_ok=True)
    except OSError:
        # A verified receipt or the starting bytes permit cleanup on a later call.
        pass


def _verify_and_record(vault, base, operation, plan, public, transaction=None):
    for rel, entry, _action in plan:
        _check_undo_path(vault, rel, entry['path'])
        if digest(_retry_io(_bytes, entry['path'])) != digest(entry['before']):
            raise OSError(f'undo read-back failed: {rel}')
    receipt = {'operation': operation, 'verified': True, 'files': public}
    if transaction is not None:
        receipt['transaction'] = transaction
    _retry_io(_atomic_bytes, base / _RECEIPT_FILE, json.dumps(receipt).encode())


def _apply(vault, base, operation, grouped, plan, public):
    changes = [(rel, entry) for rel, entry, action in plan if action != 'already_before']
    if not changes:
        _verify_and_record(vault, base, operation, plan, public)
        return

    try:
        transaction = _retry_io(_prepare_recovery, vault, base, changes)
    except OSError as exc:
        raise UndoError('Undo could not save its recovery data. Starting contents preserved.',
                        state_restored=True) from exc
    try:
        # Keep the original copy until its replacement is restored.
        for rel, entry in sorted(changes, key=lambda item: item[1]['before'] is None):
            _retry_io(_restore_file, vault, rel, entry['path'], entry['after'], entry['before'])
        _verify_and_record(vault, base, operation, plan, public, transaction)
    except (Exception, KeyboardInterrupt) as exc:
        try:
            committed = _recover(vault, base, grouped)
        except (OSError, ValueError, KeyboardInterrupt) as recovery_error:
            raise UndoError('Undo recovery is pending. Retry the same operation after resolving the error.',
                            state_restored=False) from recovery_error
        _clear_recovery(base)
        if not committed:
            if isinstance(exc, (OSError, ValueError)):
                raise UndoError(f'Undo failed ({type(exc).__name__}). Starting contents restored.',
                                state_restored=True) from exc
            raise
        return
    _clear_recovery(base)


def rollback(vault, operation, apply=False):
    V = _vault_ops_module()
    vault = Path(vault).resolve()
    with V._vault_lock(vault):
        base, grouped = _retry_io(_load_operation, vault, operation)
        pending = base / _RECOVERY_FILE
        if apply and pending.exists():
            try:
                _recover(vault, base, grouped)
                _retry_io(pending.unlink)
            except (OSError, ValueError) as exc:
                raise UndoError('Undo recovery is pending. Retry the same operation after resolving the error.',
                                state_restored=False) from exc
        plan = _retry_io(_plan, grouped)  # Preflight all files before a new undo.
        public = [{'path':rel, 'action':action, 'before_sha256':digest(e['before']),
                   'expected_after_sha256':e['after']} for rel, e, action in plan]
        if apply:
            try:
                _apply(vault, base, operation, grouped, plan, public)
            finally:
                V.invalidate_entity_index(vault)
        result = {'operation': operation, 'applied': apply, 'files': public}
        if not apply and pending.exists():
            result['reconcile_required'] = True
        return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--vault', required=True)
    p.add_argument('--operation', required=True)
    p.add_argument('--apply', action='store_true')
    a = p.parse_args()
    print(json.dumps(rollback(a.vault, a.operation, a.apply), ensure_ascii=False))


if __name__ == '__main__':
    main()
