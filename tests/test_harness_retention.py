"""Isolated report-only inventory contracts; no system-temp inventory."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest import mock

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'examples/harness-retention/retention.py'
NOW = 2_000_000_000


def module():
    spec = importlib.util.spec_from_file_location('retention', SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fixture(tmp_path, kind='scratch', count=1):
    root = tmp_path / 'inventory'
    root.mkdir()
    records = []
    for n in range(count):
        child = root / (f'pytest-{n}' if kind == 'pytest' else f'owned-{n}')
        child.mkdir()
        (child / 'data').write_bytes(b'payload')
        info = child.stat()
        records.append(dict(root=str(root), name=child.name, device=info.st_dev,
                            inode=info.st_ino, created=NOW - 100_000 + n,
                            creator_pid=999_999_999, creator_start='linux:1'))
    info = root.stat()
    config = dict(version=1, roots=[dict(path=str(root), kind=kind,
                  device=info.st_dev, inode=info.st_ino)], protected_roots=[], ownership=records)
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(config))
    return path, config, root


def invoke(mod, config, evidence='clear', cutoff=NOW):
    out = io.StringIO()
    with mock.patch.object(mod, 'holder_evidence', return_value=evidence), contextlib.redirect_stdout(out):
        code = mod.main(['--config', str(config), '--cutoff', str(cutoff)])
    assert code == 0, out.getvalue()
    return json.loads(out.getvalue())


def save(path, config):
    path.write_text(json.dumps(config))


def test_cli_report_and_mutation_rejection(tmp_path):
    path, _, root = fixture(tmp_path)
    before = snapshot(tmp_path)
    run = subprocess.run([sys.executable, '-B', str(SCRIPT), '--config', str(path),
                          '--cutoff', str(NOW)], text=True, capture_output=True)
    assert run.returncode == 0, run.stderr
    report = json.loads(run.stdout)
    assert report['cutoff'] == NOW
    assert report['roots'][0]['candidates'][0]['path'] == str(root / 'owned-0')
    assert report['roots'][0]['candidates'][0]['class'] in ('proven-eligible', 'retained')
    for option in ('--apply', '--delete', '--dry-run', '--report-file'):
        bad = subprocess.run([sys.executable, '-B', str(SCRIPT), '--config', str(path), option],
                             text=True, capture_output=True)
        assert bad.returncode == 2 and 'unrecognized arguments' in bad.stderr
    assert snapshot(tmp_path) == before, 'inventory requested filesystem changes'


def snapshot(root):
    result = {}
    for p in [root, *sorted(root.rglob('*'))]:
        s = p.lstat()
        result[str(p)] = (s.st_mode, s.st_dev, s.st_ino, s.st_size, s.st_nlink,
                          s.st_mtime_ns, s.st_ctime_ns,
                          os.readlink(p) if p.is_symlink() else None)
    return result


def test_missing_ownership_retains_without_search(tmp_path):
    path, cfg, root = fixture(tmp_path)
    cfg['ownership'] = []
    (root / 'owned-0' / 'private').mkdir()
    save(path, cfg)
    mod = module()
    with mock.patch.object(mod, 'measure', side_effect=AssertionError('unowned tree traversed')):
        item = invoke(mod, path)['roots'][0]['candidates'][0]
    assert item['class'] == 'retained' and item['reason'] == 'ownership-missing', item
    assert item['bytes'] is None and item['age_seconds'] is not None


def test_newest_three_rank_before_safety(tmp_path):
    path, _, root = fixture(tmp_path, 'pytest', 5)
    (root / 'pytest-4' / 'link').symlink_to(tmp_path / 'outside')
    report = invoke(module(), path)
    rows = {x['name']: x for x in report['roots'][0]['candidates']}
    assert [rows[f'pytest-{n}']['reason'] for n in (2, 3, 4)] == ['newest-three'] * 3
    assert all(rows[f'pytest-{n}']['class'] == 'proven-eligible' for n in (0, 1))
    assert report['roots'][0]['eligible_count'] == 2


@pytest.mark.parametrize('age,reason', [(86401, 'policy-eligible'), (86400, 'age-boundary'),
                                        (86399, 'age-boundary'), (-1, 'future-creation')])
def test_scratch_age_boundary(tmp_path, age, reason):
    path, cfg, _ = fixture(tmp_path)
    cfg['ownership'][0]['created'] = NOW - age
    save(path, cfg)
    item = invoke(module(), path)['roots'][0]['candidates'][0]
    assert item['reason'] == reason, item
    assert (item['class'] == 'proven-eligible') == (age > 86400), item


@pytest.mark.parametrize('evidence', ['live-holder', 'creator-live', 'holder-evidence-incomplete'])
def test_live_and_incomplete_evidence_retains(tmp_path, evidence):
    path, _, _ = fixture(tmp_path)
    item = invoke(module(), path, evidence)['roots'][0]['candidates'][0]
    assert item['class'] == 'retained' and item['reason'] == evidence, item


def test_symlink_never_exposes_outside_metadata(tmp_path):
    path, _, root = fixture(tmp_path)
    outside = tmp_path / 'sentinel'
    outside.mkdir()
    secret = outside / 'not-for-inventory'
    secret.write_bytes(b'x' * 12345)
    (root / 'alias').symlink_to(outside, target_is_directory=True)
    (root / 'owned-0' / 'link').symlink_to(outside, target_is_directory=True)
    before = snapshot(outside)
    rows = invoke(module(), path)['roots'][0]['candidates']
    assert all(x['class'] == 'retained' and x['bytes'] is None for x in rows), rows
    assert {x['reason'] for x in rows} == {'symlink', 'symlink-descendant'}, rows
    assert 'not-for-inventory' not in json.dumps(rows)
    assert snapshot(outside) == before


@pytest.mark.parametrize('change,reason', [
    ('version', 'version'), ('extra', 'fields'), ('boolean', 'integer'),
    ('duplicate', 'duplicate-ownership'), ('name', 'child-name'),
    ('pytest-name', 'pytest-name'), ('overlap', 'root-overlap'),
    ('protected', 'protected-overlap'), ('relative', 'canonical-path'),
    ('creator', 'creator-start'), ('duplicate-root', 'duplicate-root'),
])
def test_config_refuses_before_inventory(tmp_path, change, reason, capsys):
    path, cfg, root = fixture(tmp_path, 'pytest')
    if change == 'version': cfg['version'] = 2
    if change == 'extra': cfg['unknown'] = 1
    if change == 'boolean': cfg['ownership'][0]['created'] = True
    if change == 'duplicate': cfg['ownership'] *= 2
    if change == 'name': cfg['ownership'][0]['name'] = '../outside'
    if change == 'pytest-name': cfg['ownership'][0]['name'] = 'pytest-01'
    if change == 'overlap': cfg['roots'].append(dict(cfg['roots'][0], path=str(root / 'nested')))
    if change == 'protected': cfg['protected_roots'] = [str(root / 'receipts')]
    if change == 'relative': cfg['roots'][0]['path'] = 'relative'
    if change == 'creator': cfg['ownership'][0]['creator_start'] = '1'
    if change == 'duplicate-root': cfg['roots'] *= 2
    save(path, cfg)
    mod = module()
    with mock.patch.object(mod, 'inventory', side_effect=AssertionError('invalid config scanned')):
        assert mod.main(['--config', str(path)]) == 2
    assert reason in capsys.readouterr().err


def test_absent_and_changed_roots(tmp_path):
    path, cfg, root = fixture(tmp_path)
    mod = module()
    cfg['roots'][0]['inode'] += 1
    save(path, cfg)
    assert invoke(mod, path)['roots'][0]['reason'] == 'root-identity-changed'
    cfg['roots'][0]['path'] = str(tmp_path / 'absent')
    cfg['ownership'] = []
    save(path, cfg)
    assert invoke(mod, path)['roots'][0]['reason'] == 'root-unavailable'
    cfg['roots'] = []
    save(path, cfg)
    assert invoke(mod, path)['roots'] == []


def test_symlink_root_component_retains(tmp_path):
    path, cfg, root = fixture(tmp_path)
    alias = tmp_path / 'alias'
    alias.symlink_to(root, target_is_directory=True)
    cfg['roots'][0]['path'] = str(alias)
    cfg['ownership'] = []
    save(path, cfg)
    assert invoke(module(), path)['roots'][0]['reason'] == 'root-unavailable'


def test_identity_replacement_during_evidence(tmp_path):
    path, _, root = fixture(tmp_path)
    mod = module()
    def replace(*args):
        (root / 'owned-0').rename(root / 'moved')
        (root / 'owned-0').mkdir()
        return 'clear'
    out = io.StringIO()
    with mock.patch.object(mod, 'holder_evidence', side_effect=replace), contextlib.redirect_stdout(out):
        assert mod.main(['--config', str(path), '--cutoff', str(NOW)]) == 0
    item = json.loads(out.getvalue())['roots'][0]['candidates'][0]
    assert item['class'] == 'retained' and item['reason'] == 'identity-changed', item
    assert item['bytes'] is None


def test_tree_change_during_evidence(tmp_path):
    path, _, root = fixture(tmp_path)
    mod = module()
    def change(*args):
        (root / 'owned-0' / 'data').write_bytes(b'changed')
        return 'clear'
    out = io.StringIO()
    with mock.patch.object(mod, 'holder_evidence', side_effect=change), contextlib.redirect_stdout(out):
        assert mod.main(['--config', str(path), '--cutoff', str(NOW)]) == 0
    item = json.loads(out.getvalue())['roots'][0]['candidates'][0]
    assert item['class'] == 'retained' and item['reason'] == 'identity-changed', item


def test_bytes_hardlinks_sparse_and_protected_metadata(tmp_path):
    path, _, root = fixture(tmp_path)
    child = root / 'owned-0'
    os.link(child / 'data', child / 'alias')
    with (child / 'sparse').open('wb') as stream:
        stream.truncate(1_000_000)
    item = invoke(module(), path)['roots'][0]['candidates'][0]
    assert item['class'] == 'proven-eligible'
    assert item['bytes'] == (child / 'sparse').stat().st_blocks * 512, item
    (child / '.git').write_text('gitdir: private')
    item = invoke(module(), path)['roots'][0]['candidates'][0]
    assert item['reason'] == 'protected-content' and item['bytes'] is None


def test_unreadable_and_cross_device_retains(tmp_path):
    path, _, root = fixture(tmp_path)
    (root / 'owned-0' / 'blocked').mkdir()
    mod = module()
    real_open, real_stat = os.open, os.stat
    def unreadable(name, *args, **kwargs):
        if name == 'blocked':
            raise PermissionError('isolated unreadable directory')
        return real_open(name, *args, **kwargs)
    def other_device(name, *args, **kwargs):
        info = real_stat(name, *args, **kwargs)
        if name == 'blocked':
            values = list(info)
            values[2] += 1
            info = os.stat_result(values)
        return info
    with mock.patch.object(mod.os, 'open', side_effect=unreadable):
        item = invoke(mod, path)['roots'][0]['candidates'][0]
    assert item['reason'] == 'unreadable-tree' and item['bytes'] is None, item
    with mock.patch.object(mod.os, 'stat', side_effect=other_device):
        item = invoke(mod, path)['roots'][0]['candidates'][0]
    assert item['reason'] == 'cross-device' and item['bytes'] is None, item


def test_actual_distinct_process_holder_and_pid_reuse(tmp_path):
    path, cfg, root = fixture(tmp_path)
    mod = module()
    code = ('import os,sys; f=open(sys.argv[1]); os.chdir(sys.argv[2]); '
            'print("ready", flush=True); sys.stdin.read()')
    proc = subprocess.Popen([sys.executable, '-B', '-c', code,
                             str(root / 'owned-0' / 'data'), str(root / 'owned-0')],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == 'ready'
        record = cfg['ownership'][0]
        record['creator_pid'] = proc.pid
        record['creator_start'] = 'linux:0'  # Deliberately stale identity, not creator proof.
        info = (root / 'owned-0').stat()
        result = mod.holder_evidence(root / 'owned-0', {(info.st_dev, info.st_ino)}, record)
        if sys.platform == 'linux':
            assert result == 'live-holder', result
        else:
            assert result == 'holder-evidence-incomplete', result
        assert mod.creator_matches('linux:0', 'linux:123') is False
        assert mod.creator_matches('linux:123', 'linux:123') is True
    finally:
        proc.communicate('', timeout=10)


@pytest.mark.parametrize('holder', ['clear', 'fd', 'cwd', 'maps', 'incomplete', 'creator', 'reuse',
                                   'hidden-tasks', 'virtual-proc', 'missing-ino', 'non-proc',
                                   'fd-churn', 'darwin-start', 'cwd-deleted-name',
                                   'root-deleted-name', 'exe-deleted-name', 'fd-deleted-name',
                                   'kernel-deleted', 'inotify', 'inotify-first', 'inotify-second',
                                   'inotify-directory', 'inotify-clear', 'inotify-handle',
                                   'inotify-malformed', 'inotify-incomplete', 'inotify-bad-handle',
                                   'inotify-kernel-clear', 'inotify-kernel-held',
                                   'inotify-kernel-double-space', 'inotify-kernel-tab',
                                   'unknown-reference', 'duplicate-ino', 'malformed-fdinfo'])
def test_linux_evidence_metadata_boundary(tmp_path, holder):
    path, cfg, root = fixture(tmp_path)
    child = root / 'owned-0'
    if holder.endswith('-deleted-name'):
        renamed = child.with_name(child.name + ' (deleted)')
        child.rename(renamed)
        child = renamed
        cfg['ownership'][0]['name'] = child.name
    mod = module()
    procroot = tmp_path / 'proc'
    process = procroot / '123'
    task = process / 'task' / '123'
    (task / 'fd').mkdir(parents=True)
    (task / 'fdinfo').mkdir()
    (procroot / 'self').mkdir()
    (procroot / 'self' / 'mountinfo').write_text('1 0 0:1 / /proc rw - proc proc rw\n')
    (procroot / 'loadavg').write_text('0 0 0 1/1 123\n')
    metadata = '123 (a tricky ) name) S ' + '0 ' * 18 + '456 0\n'
    (process / 'stat').write_text(metadata)
    (task / 'stat').write_text(metadata)
    for name in ('cwd', 'root', 'exe'):
        target = '/unrelated'
        if (holder == 'cwd' and name == 'cwd') or holder == name + '-deleted-name':
            target = str(child)
        if holder == 'kernel-deleted' and name == 'cwd':
            target = str(child) + ' (deleted)'
        (task / name).symlink_to(target)
    info = (child if holder == 'inotify-directory' else child / 'data').stat()
    if holder in ('fd', 'fd-deleted-name', 'missing-ino', 'fd-churn', 'unknown-reference',
                  'duplicate-ino', 'malformed-fdinfo') or holder.startswith('inotify'):
        target = child if holder == 'fd-deleted-name' else child / 'data' if holder == 'fd' else Path('/unrelated')
        (task / 'fd' / '8').symlink_to(target)
        text = f'ino:\t{info.st_ino}\n' if holder == 'fd' else 'ino:\t0\n'
        if holder.startswith('inotify-kernel-'):
            assert info.st_ino not in (1, 1066) and child.stat().st_ino not in (1, 1066)
            (task / 'fd' / '8').unlink()
            (task / 'fd' / '8').symlink_to('anon_inode:inotify')
            text = 'pos:\t0\nflags:\t02000000\nmnt_id:\t16\nino:\t1066\n'
        if holder == 'missing-ino':
            text = 'pos:\t0\n'
        if holder.startswith('inotify'):
            watch_ino = 0 if holder == 'inotify-clear' else info.st_ino
            watch = f'inotify wd:1 ino:{watch_ino:x} sdev:1 mask:fff ignored_mask:0'
            if holder == 'inotify-handle':
                watch += ' fhandle-bytes:2 fhandle-type:1 f_handle:abcd'
            if holder == 'inotify-bad-handle':
                watch = 'inotify wd:1 ino:0 sdev:1 mask:fff ignored_mask:0 fhandle-bytes:2 fhandle-type:1 f_handle:ab'
            if holder == 'inotify-malformed':
                watch = 'inotify wd:1 ino:not-hex sdev:1 mask:fff ignored_mask:0'
            if holder == 'inotify-incomplete':
                watch = 'inotify wd:1 sdev:1 mask:fff ignored_mask:0'
            if holder.startswith('inotify-kernel-'):
                watch_ino = info.st_ino if holder == 'inotify-kernel-held' else 1
                watch = f'inotify wd:1 ino:{watch_ino:x} sdev:1 mask:fff ignored_mask:0'
                watch += {'inotify-kernel-double-space': '  ',
                          'inotify-kernel-tab': '\t'}.get(holder, ' ')
            if holder == 'inotify-second':
                text += 'inotify wd:2 ino:0 sdev:1 mask:fff ignored_mask:0\n'
            text += watch + '\n'
            if holder == 'inotify-first':
                text += 'inotify wd:2 ino:0 sdev:1 mask:fff ignored_mask:0\n'
        if holder == 'unknown-reference':
            text += 'future-watch ino:1 device:1\n'
        if holder == 'duplicate-ino':
            text += 'ino:\t0\n'
        if holder == 'malformed-fdinfo':
            text += 'pos\n'
        (task / 'fdinfo' / '8').write_text(text)
    maps = ''
    if holder == 'maps':
        maps = f'1000-2000 r--p 0 {os.major(info.st_dev):x}:{os.minor(info.st_dev):x} {info.st_ino} /unrelated\n'
    (task / 'maps').write_text(maps)
    if holder == 'incomplete':
        (task / 'maps').unlink()
    if holder == 'hidden-tasks':
        (procroot / 'loadavg').write_text('0 0 0 1/2 123\n')
    if holder == 'virtual-proc':
        with (procroot / 'self' / 'mountinfo').open('a') as stream:
            stream.write('2 1 0:2 / /proc/loadavg rw - fuse fake rw\n')
    if holder == 'non-proc':
        (procroot / 'self' / 'mountinfo').write_text('1 0 0:1 / /proc rw - tmpfs tmpfs rw\n')
    record = dict(cfg['ownership'][0], creator_pid=123,
                  creator_start='linux:456' if holder == 'creator' else 'linux:111')
    if holder == 'darwin-start':
        record['creator_start'] = 'darwin:123:456'
    cfg['ownership'][0] = record
    save(path, cfg)
    real_iterdir = Path.iterdir
    fd_reads = 0
    def iterdir(directory):
        nonlocal fd_reads
        if directory == task / 'fd':
            fd_reads += 1
            if holder == 'fd-churn' and fd_reads % 2 == 0:
                return iter([])
        return real_iterdir(directory)
    real_path = Path
    def paths(value):
        return procroot if value == '/proc' else real_path(value)
    out = io.StringIO()
    with mock.patch.object(mod.sys, 'platform', 'linux'), mock.patch.object(mod, 'Path', side_effect=paths), \
            mock.patch.object(Path, 'iterdir', iterdir):
        evidence = mod.holder_evidence(child, {(info.st_dev, info.st_ino)}, record)
        with contextlib.redirect_stdout(out):
            assert mod.main(['--config', str(path), '--cutoff', str(NOW)]) == 0
    expected = {'clear': 'clear', 'reuse': 'clear', 'creator': 'creator-live',
                'incomplete': 'holder-evidence-incomplete', 'hidden-tasks': 'holder-evidence-incomplete',
                'virtual-proc': 'holder-evidence-incomplete',
                'missing-ino': 'holder-evidence-incomplete', 'non-proc': 'holder-evidence-incomplete',
                'fd-churn': 'holder-evidence-incomplete', 'darwin-start': 'holder-evidence-incomplete',
                'inotify-clear': 'clear', 'inotify-malformed': 'holder-evidence-incomplete',
                'inotify-incomplete': 'holder-evidence-incomplete',
                'inotify-bad-handle': 'holder-evidence-incomplete',
                'inotify-kernel-clear': 'clear',
                'inotify-kernel-double-space': 'holder-evidence-incomplete',
                'inotify-kernel-tab': 'holder-evidence-incomplete',
                'unknown-reference': 'holder-evidence-incomplete',
                'duplicate-ino': 'holder-evidence-incomplete',
                'malformed-fdinfo': 'holder-evidence-incomplete'}.get(holder, 'live-holder')
    row = json.loads(out.getvalue())['roots'][0]['candidates'][0]
    assert row['reason'] == ('policy-eligible' if expected == 'clear' else expected), (holder, row)
    assert (row['class'] == 'proven-eligible') == (expected == 'clear'), (holder, row)
    if expected != 'clear':
        assert row['bytes'] is None, (holder, row)
    elif holder == 'inotify-kernel-clear':
        assert row['bytes'] == info.st_blocks * 512, (holder, row)
    assert evidence == expected, (holder, evidence)


def test_protected_worktree_root_never_recurses(tmp_path):
    path, _, root = fixture(tmp_path)
    (root / '.git').write_text('gitdir: elsewhere')
    mod = module()
    with mock.patch.object(mod, 'measure', side_effect=AssertionError('protected worktree scanned')):
        report = invoke(mod, path)['roots'][0]
    assert report['reason'] == 'protected-content'
    assert report['eligible_count'] == 0 and report['candidates'] == []


def test_numeric_tie_break_and_unowned_newer_run(tmp_path):
    path, cfg, root = fixture(tmp_path, 'pytest', 6)
    (root / 'pytest-4').rename(root / 'pytest-10')
    cfg['ownership'][4]['name'] = 'pytest-10'
    (root / 'pytest-5').rename(root / 'pytest-9')
    cfg['ownership'][5]['name'] = 'pytest-9'
    for record in cfg['ownership']:
        record['created'] = NOW - 100_000
    (root / 'pytest-999').mkdir()
    save(path, cfg)
    rows = {r['name']: r for r in invoke(module(), path)['roots'][0]['candidates']}
    assert {n for n, r in rows.items() if r['reason'] == 'newest-three'} == {'pytest-3', 'pytest-9', 'pytest-10'}
    assert rows['pytest-999']['reason'] == 'ownership-missing'


@pytest.mark.parametrize('field', ['device', 'inode'])
def test_stale_ownership_at_entry_retains(tmp_path, field):
    path, cfg, _ = fixture(tmp_path)
    cfg['ownership'][0][field] += 1
    save(path, cfg)
    row = invoke(module(), path)['roots'][0]['candidates'][0]
    assert (row['class'], row['reason'], row['bytes']) == ('retained', 'identity-changed', None), row


def test_absolute_parent_alias_of_protected_root_refuses(tmp_path, capsys):
    path, cfg, root = fixture(tmp_path)
    (tmp_path / 'other').mkdir()
    alias = str(tmp_path) + '/other/../inventory'
    cfg['roots'][0]['path'] = alias
    cfg['ownership'][0]['root'] = alias
    cfg['protected_roots'] = [str(root)]
    save(path, cfg)
    assert module().main(['--config', str(path)]) == 2, 'protected alias accepted'
    assert capsys.readouterr().err == 'config-refused: canonical-path\n'


def test_fifo_descendant_retains(tmp_path):
    path, _, root = fixture(tmp_path)
    os.mkfifo(root / 'owned-0' / 'pipe')
    row = invoke(module(), path)['roots'][0]['candidates'][0]
    assert (row['class'], row['reason'], row['bytes']) == ('retained', 'special-file', None), row


def test_recorded_regular_file_retains(tmp_path):
    path, cfg, root = fixture(tmp_path)
    child = root / 'owned-file'
    child.write_bytes(b'fixture')
    cfg['ownership'] = [dict(cfg['ownership'][0], name=child.name,
                             device=child.stat().st_dev, inode=child.stat().st_ino)]
    save(path, cfg)
    rows = invoke(module(), path)['roots'][0]['candidates']
    row = next(row for row in rows if row['name'] == child.name)
    assert (row['class'], row['reason'], row['bytes']) == ('retained', 'not-directory', None), row


def test_protected_component_in_root_path_retains(tmp_path):
    base = tmp_path / 'worktrees'
    base.mkdir()
    path, _, _ = fixture(base)
    report = invoke(module(), path)['roots'][0]
    assert report['reason'] == 'protected-content', report
    assert report['eligible_count'] == 0 and report['candidates'] == [], report


def test_root_reopen_identity_mismatch_retains(tmp_path):
    path, _, root = fixture(tmp_path)
    mod = module()
    real_open = mod.open_absolute
    opens = 0
    def reopen(name):
        nonlocal opens
        if name == str(root):
            opens += 1
            if opens == 2:
                root.rename(tmp_path / 'moved-root')
                root.mkdir()
        return real_open(name)
    with mock.patch.object(mod, 'open_absolute', side_effect=reopen):
        report = invoke(mod, path)['roots'][0]
    assert report['reason'] == 'identity-changed', report
    row = report['candidates'][0]
    assert (row['class'], row['reason'], row['bytes']) == ('retained', 'identity-changed', None), row
    assert report['eligible_count'] == 0 and report['potentially_reclaimable_bytes'] == 0, report


@pytest.mark.parametrize('change,reason', [
    ('duplicate-field', 'duplicate-field'),
    ('duplicate-protected-root', 'duplicate-protected-root'),
    ('ownership-root', 'ownership-root'), ('root-kind', 'root-kind'),
    ('roots-list', 'fields'), ('protected_roots-list', 'fields'), ('ownership-list', 'fields'),
])
def test_additional_config_refusals(tmp_path, change, reason):
    path, cfg, _ = fixture(tmp_path)
    if change == 'duplicate-protected-root':
        cfg['protected_roots'] = [str(tmp_path / 'protected')] * 2
    if change == 'ownership-root':
        cfg['ownership'][0]['root'] = str(tmp_path / 'undeclared')
    if change == 'root-kind':
        cfg['roots'][0]['kind'] = 'unsupported'
    if change.endswith('-list'):
        cfg[change.removesuffix('-list')] = {}
        if change == 'roots-list':
            cfg['ownership'] = []
    save(path, cfg)
    if change == 'duplicate-field':
        path.write_text(path.read_text().replace('"version": 1', '"version": 1, "version": 1'))
    run = subprocess.run([sys.executable, '-B', str(SCRIPT), '--config', str(path),
                          '--cutoff', str(NOW)], text=True, capture_output=True, timeout=10)
    assert run.returncode == 2 and run.stdout == '', (change, run)
    assert run.stderr == f'config-refused: {reason}\n', (change, run.stderr)


def test_fifo_config_refuses_without_reading(tmp_path):
    config = tmp_path / 'config.fifo'
    os.mkfifo(config)
    run = subprocess.run([sys.executable, '-B', str(SCRIPT), '--config', str(config)],
                         text=True, capture_output=True, timeout=10)
    assert run.returncode == 2 and run.stdout == '', run
    assert run.stderr == 'config-refused: config-not-regular\n', run.stderr
