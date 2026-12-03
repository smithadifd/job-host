#!/usr/bin/env python3
"""Read-only, provenance-bound retention inventory. No deletion authority."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import stat
import sys
import time

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
PYTEST_NAME = re.compile(r'pytest-(0|[1-9][0-9]*)\Z')
START = re.compile(r'(linux:[0-9]+|darwin:[0-9]+:[0-9]+)\Z')
PROTECTED_NAMES = {'.git', '.seat', 'receipts', 'receipt-store', 'seats', 'worktrees'}


class Invalid(ValueError):
    pass


class Retain(Exception):
    pass


def fields(value, names):
    if not isinstance(value, dict) or set(value) != set(names.split()):
        raise Invalid('fields')


def integer(value, minimum=0):
    if type(value) is not int or value < minimum:
        raise Invalid('integer')


def canonical(value):
    if (not isinstance(value, str) or not value.startswith('/') or '\0' in value
            or value.startswith('//') or os.path.normpath(value) != value):
        raise Invalid('canonical-path')
    return value


def overlaps(a, b):
    return a == b or a.startswith(b.rstrip('/') + '/') or b.startswith(a.rstrip('/') + '/')


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Invalid('duplicate-field')
        result[key] = value
    return result


def open_absolute(path):
    """Pin every directory component; never resolve a filesystem symlink."""
    fd = os.open('/', DIR_FLAGS)
    try:
        for part in Path(path).parts[1:]:
            next_fd = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def load_config(path):
    canonical(path)
    parent = open_absolute(str(Path(path).parent))
    try:
        fd = os.open(Path(path).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise Invalid('config-not-regular')
            config = json.load(stream, object_pairs_hook=unique_object)
    finally:
        os.close(parent)
    fields(config, 'version roots protected_roots ownership')
    if type(config['version']) is not int or config['version'] != 1:
        raise Invalid('version')
    for key in ('roots', 'protected_roots', 'ownership'):
        if not isinstance(config[key], list):
            raise Invalid('fields')
    roots = {}
    for root in config['roots']:
        fields(root, 'path kind device inode')
        path = canonical(root['path'])
        if root['kind'] not in ('pytest', 'scratch'):
            raise Invalid('root-kind')
        integer(root['device'])
        integer(root['inode'], 1)
        if path in roots:
            raise Invalid('duplicate-root')
        if any(overlaps(path, other) for other in roots):
            raise Invalid('root-overlap')
        roots[path] = root
    protected = []
    for path in config['protected_roots']:
        canonical(path)
        if path in protected:
            raise Invalid('duplicate-protected-root')
        if any(overlaps(path, root) for root in roots):
            raise Invalid('protected-overlap')
        protected.append(path)
    seen = set()
    for record in config['ownership']:
        fields(record, 'root name device inode created creator_pid creator_start')
        if not isinstance(record['root'], str) or record['root'] not in roots:
            raise Invalid('ownership-root')
        name = record['name']
        if not isinstance(name, str) or not name or name in ('.', '..') or '/' in name or '\0' in name:
            raise Invalid('child-name')
        if roots[record['root']]['kind'] == 'pytest' and not PYTEST_NAME.fullmatch(name):
            raise Invalid('pytest-name')
        for key in ('device', 'created'):
            integer(record[key])
        for key in ('inode', 'creator_pid'):
            integer(record[key], 1)
        if not isinstance(record['creator_start'], str) or not START.fullmatch(record['creator_start']):
            raise Invalid('creator-start')
        key = (record['root'], name)
        if key in seen:
            raise Invalid('duplicate-ownership')
        seen.add(key)
    return config


def identity(info):
    return info.st_dev, info.st_ino


def fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_nlink,
            info.st_mtime_ns, info.st_ctime_ns, info.st_blocks)


def measure(parent, name, device):
    """Return allocated regular-file bytes and a complete metadata snapshot."""
    entries = {}
    seen = set()
    total = 0

    def walk(parent_fd, child_name, relative):
        nonlocal total
        before = os.stat(child_name, dir_fd=parent_fd, follow_symlinks=False)
        if stat.S_ISLNK(before.st_mode):
            raise Retain('symlink-descendant')
        if before.st_dev != device:
            raise Retain('cross-device')
        if child_name in PROTECTED_NAMES:
            raise Retain('protected-content')
        entries[relative] = fingerprint(before)
        if stat.S_ISDIR(before.st_mode):
            fd = os.open(child_name, DIR_FLAGS, dir_fd=parent_fd)
            try:
                if fingerprint(os.fstat(fd)) != fingerprint(before):
                    raise Retain('identity-changed')
                for child in sorted(os.listdir(fd)):
                    walk(fd, child, relative + '/' + child)
                if fingerprint(os.fstat(fd)) != fingerprint(before):
                    raise Retain('identity-changed')
            finally:
                os.close(fd)
        elif stat.S_ISREG(before.st_mode):
            key = identity(before)
            if before.st_nlink == 1 and key not in seen:
                total += before.st_blocks * 512
                seen.add(key)
        else:
            raise Retain('special-file')
        if fingerprint(os.stat(child_name, dir_fd=parent_fd, follow_symlinks=False)) != fingerprint(before):
            raise Retain('identity-changed')

    try:
        walk(parent, name, name)
    except OSError as error:
        raise Retain('unreadable-tree') from error
    return total, entries


def creator_matches(recorded, observed):
    return recorded == observed


def process_start(task):
    # /proc stat is kernel process metadata, not candidate file content.
    text = (task / 'stat').read_text()
    return 'linux:' + text[text.rfind(')') + 2:].split()[19]


def thread_coverage(proc):
    """Cross-check visible tasks against Linux's system-wide nr_threads."""
    mounts = (proc / 'self' / 'mountinfo').read_text().splitlines()
    proc_mount = False
    for line in mounts:
        left, right = line.split(' - ', 1)
        mountpoint = left.split()[4]
        if mountpoint == '/proc':
            proc_mount = right.split()[0] == 'proc'
        elif mountpoint.startswith('/proc/'):
            # Reject bind/virtualized evidence, including loadavg replacements.
            return None
    if not proc_mount:
        return None
    return int((proc / 'loadavg').read_text().split()[3].split('/')[1])


def holder_evidence(path, identities, record):
    """Linux only. Any missing process/thread evidence makes coverage incomplete."""
    if sys.platform != 'linux' or not record['creator_start'].startswith('linux:'):
        return 'holder-evidence-incomplete'
    proc = Path('/proc')
    live = False
    incomplete = False
    inodes = {ino for _, ino in identities}
    prefix = str(path) + '/'

    def held(target):
        # readlink inspects kernel references; it does not follow them.
        # A literal name can end with the kernel's deleted-reference suffix.
        if target == str(path) or target.startswith(prefix):
            return True
        target = target.removesuffix(' (deleted)')
        return target == str(path) or target.startswith(prefix)

    try:
        expected_threads = thread_coverage(proc)
        observed_tasks = set()
        processes = sorted(p for p in proc.iterdir() if p.name.isdecimal())
        for process in processes:
            try:
                start = process_start(process)
                if int(process.name) == record['creator_pid'] and creator_matches(record['creator_start'], start):
                    return 'creator-live'
                tasks = sorted((process / 'task').iterdir())
                observed_tasks.update(t.name for t in tasks)
                for task in tasks:
                    first = process_start(task)
                    for name in ('cwd', 'root', 'exe'):
                        try:
                            live |= held(os.readlink(task / name))
                        except FileNotFoundError:
                            if name != 'exe':
                                raise
                    fds = sorted((task / 'fd').iterdir())
                    for fd in fds:
                        try:
                            live |= held(os.readlink(fd))
                            text = (task / 'fdinfo' / fd.name).read_text()
                        except FileNotFoundError:
                            if int(process.name) == os.getpid():
                                continue
                            raise
                        values = {}
                        for line in text.splitlines():
                            if line.startswith('inotify '):
                                watch = re.fullmatch(
                                    r'inotify wd:[0-9a-f]+ ino:([0-9a-f]+) sdev:[0-9a-f]+'
                                    r' mask:[0-9a-f]+ ignored_mask:[0-9a-f]+'
                                    r'(?: fhandle-bytes:([0-9a-f]+) fhandle-type:[0-9a-f]+'
                                    r' f_handle:([0-9a-f]+)| )?', line)
                                if watch is None:
                                    incomplete = True
                                elif watch[2] is not None and len(watch[3]) != int(watch[2], 16) * 2:
                                    incomplete = True
                                elif int(watch[1], 16) in inodes:
                                    live = True
                            else:
                                key, separator, value = line.partition(':')
                                if not separator or key not in ('pos', 'flags', 'mnt_id', 'ino') or key in values:
                                    incomplete = True
                                else:
                                    values[key] = value
                        if 'ino' not in values:
                            incomplete = True
                        elif int(values['ino'].strip()) in inodes:
                            live = True
                    after_fds = {p.name for p in (task / 'fd').iterdir()}
                    if after_fds != {p.name for p in fds} and int(process.name) != os.getpid():
                        incomplete = True
                    for line in (task / 'maps').read_text().splitlines():
                        parts = line.split(None, 5)
                        if len(parts) < 5:
                            raise ValueError('maps')
                        major, minor = (int(x, 16) for x in parts[3].split(':'))
                        if (os.makedev(major, minor), int(parts[4])) in identities:
                            live = True
                    if first != process_start(task):
                        incomplete = True
                if start != process_start(process):
                    incomplete = True
                if {t.name for t in (process / 'task').iterdir()} != {t.name for t in tasks}:
                    incomplete = True
            except (OSError, ValueError, IndexError):
                incomplete = True
        if {p.name for p in proc.iterdir() if p.name.isdecimal()} != {p.name for p in processes}:
            incomplete = True
        if expected_threads is None or len(observed_tasks) != expected_threads or thread_coverage(proc) != expected_threads:
            incomplete = True
    except (OSError, ValueError, IndexError):
        incomplete = True
    if live:
        return 'live-holder'
    return 'holder-evidence-incomplete' if incomplete else 'clear'


def candidate_row(root, name, info, record, cutoff):
    return dict(name=name, path=root + '/' + name, **{'class': 'retained'},
                reason='ownership-missing', bytes=None,
                age_seconds=cutoff - (record['created'] if record else int(info.st_mtime))
                if info is not None else None)


def inventory(config, cutoff):
    reports = []
    records = {(r['root'], r['name']): r for r in config['ownership']}
    for root in sorted(config['roots'], key=lambda r: r['path']):
        path = root['path']
        result = dict(path=path, kind=root['kind'], reason='ok', candidates=[])
        reports.append(result)
        fd = None
        try:
            fd = open_absolute(path)
            root_info = os.fstat(fd)
            if identity(root_info) != (root['device'], root['inode']):
                raise Retain('root-identity-changed')
            if any(part in PROTECTED_NAMES for part in Path(path).parts):
                raise Retain('protected-content')
            children = set(os.listdir(fd))
            if children & PROTECTED_NAMES:
                raise Retain('protected-content')
            names = sorted(children | {r['name'] for r in config['ownership'] if r['root'] == path})
            verified = {}
            for name in names:
                record = records.get((path, name))
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except OSError:
                    info = None
                row = candidate_row(path, name, info, record, cutoff)
                result['candidates'].append(row)
                if info is None:
                    row['reason'] = 'candidate-unavailable'
                elif stat.S_ISLNK(info.st_mode):
                    row['reason'] = 'symlink'
                elif name in PROTECTED_NAMES:
                    row['reason'] = 'protected-content'
                elif record is None:
                    pass
                elif identity(info) != (record['device'], record['inode']):
                    row['reason'] = 'identity-changed'
                elif not stat.S_ISDIR(info.st_mode):
                    row['reason'] = 'not-directory'
                elif info.st_dev != root['device']:
                    row['reason'] = 'cross-device'
                else:
                    verified[name] = (record, info, row)
            newest = set()
            if root['kind'] == 'pytest':
                ranked = sorted(verified, key=lambda n: (verified[n][0]['created'], int(n[7:])), reverse=True)
                newest = set(ranked[:3])
            for name, (record, info, row) in verified.items():
                if name in newest:
                    row['reason'] = 'newest-three'
                    continue
                if record['created'] > cutoff:
                    row['reason'] = 'future-creation'
                    continue
                if root['kind'] == 'scratch' and cutoff - record['created'] <= 86400:
                    row['reason'] = 'age-boundary'
                    continue
                try:
                    amount, snapshot = measure(fd, name, root['device'])
                    if snapshot[name] != fingerprint(info):
                        raise Retain('identity-changed')
                    identities = {(value[0], value[1]) for value in snapshot.values()}
                    evidence = holder_evidence(Path(path) / name, identities, record)
                    second_amount, second_snapshot = measure(fd, name, root['device'])
                    if snapshot != second_snapshot or amount != second_amount:
                        raise Retain('identity-changed')
                    if evidence != 'clear':
                        raise Retain(evidence)
                    row.update({'class': 'proven-eligible', 'reason': 'policy-eligible', 'bytes': amount})
                except Retain as error:
                    row['reason'] = str(error)
            check = open_absolute(path)
            try:
                if fingerprint(os.fstat(check)) != fingerprint(root_info):
                    raise Retain('identity-changed')
            finally:
                os.close(check)
        except (OSError, Retain) as error:
            reason = str(error) if isinstance(error, Retain) else 'root-unavailable'
            result['reason'] = reason
            for row in result['candidates']:
                row.update({'class': 'retained', 'reason': reason, 'bytes': None})
        finally:
            if fd is not None:
                os.close(fd)
        rows = result['candidates']
        result['eligible_count'] = sum(r['class'] == 'proven-eligible' for r in rows)
        result['retained_count'] = sum(r['class'] == 'retained' for r in rows)
        result['retained_reasons'] = dict(sorted(Counter(r['reason'] for r in rows if r['class'] == 'retained').items()))
        result['potentially_reclaimable_bytes'] = sum(r['bytes'] for r in rows if r['class'] == 'proven-eligible')
        result['unknown_bytes_count'] = sum(r['bytes'] is None for r in rows)
    return dict(version=1, cutoff=cutoff, byte_unit='allocated-512-byte-blocks-as-bytes', roots=reports)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--config', required=True, help='canonical absolute version-1 JSON config')
    parser.add_argument('--cutoff', type=int, help='one run-wide UTC epoch seconds (default: current time)')
    args = parser.parse_args(argv)
    cutoff = int(time.time()) if args.cutoff is None else args.cutoff
    try:
        integer(cutoff)
        config = load_config(args.config)
    except (Invalid, OSError, ValueError, UnicodeError) as error:
        print('config-refused: ' + str(error), file=sys.stderr)
        return 2
    print(json.dumps(inventory(config, cutoff), sort_keys=True, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
