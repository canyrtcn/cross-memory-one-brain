"""Before-images for MCP writes. Store outside the vault; restore only unchanged effects.

Run as CLI: python write_history.py --vault PATH --operation ID [--apply]
Without --apply this prints a metadata-only rollback plan. Never truncates history.
"""
import argparse
import contextvars
import functools
import hashlib
import json
import os
import tempfile
import uuid
from pathlib import Path

_ACTIVE = contextvars.ContextVar('obsidian_write_history', default=None)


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


def history_base(vault, lock_path=None):
    # Existing undo IDs are profile-local, independent of write coordination.
    if lock_path is None:
        # This also initializes the platform module path for direct CLI imports.
        import vault_ops as V
        lock_path = V._lock_path

    key = hashlib.sha256(str(vault.resolve()).casefold().encode()).hexdigest()[:24]
    return lock_path(vault).parent / 'obsidian-undo' / key


def tracked(fn):
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        vault = fn.__globals__['resolve_vault']().resolve()
        state = {'operation': uuid.uuid4().hex, 'vault': str(vault),
                 'action': fn.__name__, 'entries': []}
        token = _ACTIVE.set(state)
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
    state = _ACTIVE.get()
    if state is None:
        return
    vault = Path(state['vault']).resolve()
    path = Path(path)
    resolved = path.resolve()
    if not resolved.is_relative_to(vault) or resolved == vault:
        raise ValueError('history path outside vault')
    rel = resolved.relative_to(vault).as_posix()
    previous = _bytes(path)
    base = history_base(vault) / state['operation']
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


def _load_plan(vault, operation):
    import vault_ops as V
    if len(operation) != 32 or any(c not in '0123456789abcdef' for c in operation):
        raise ValueError('invalid operation id')
    base = history_base(vault) / operation
    state = json.loads((base / 'manifest.json').read_text(encoding='utf-8'))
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
        image = None if image_name is None else (base / image_name).read_bytes()
        if digest(image) != e['before']:
            raise ValueError('before-image checksum mismatch')
        grouped[e['path']] = {'path':p, 'before':prev['before'] if prev else image,
                               'after':e['after']}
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
    return base, plan


def rollback(vault, operation, apply=False):
    import vault_ops as V
    vault = Path(vault).resolve()
    with V._vault_lock(vault):
        base, plan = _load_plan(vault, operation)  # Preflight ALL files before ANY mutation.
        public = [{'path':rel, 'action':action, 'before_sha256':digest(e['before']),
                   'expected_after_sha256':e['after']} for rel, e, action in plan]
        if apply:
            for _rel, e, action in plan:
                if action == 'remove_created':
                    e['path'].unlink()
                elif action == 'restore':
                    _atomic_bytes(e['path'], e['before'])
            for _rel, e, _action in plan:
                if digest(_bytes(e['path'])) != digest(e['before']):
                    raise OSError('undo read-back failed; inspect before retrying')
            _atomic_bytes(base/'undo_receipt.json', json.dumps({'operation':operation,
                          'verified':True,'files':public}).encode())
        return {'operation':operation,'applied':apply,'files':public}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--vault', required=True)
    p.add_argument('--operation', required=True)
    p.add_argument('--apply', action='store_true')
    a = p.parse_args()
    print(json.dumps(rollback(a.vault, a.operation, a.apply), ensure_ascii=False))


if __name__ == '__main__':
    main()
