"""有序事件为事实源，快照仅用于读取。所有写操作在同一作用域锁内完成。"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path


def require(condition, message):
    if not condition:
        raise ValueError(message)


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r'[\w-][\w.-]*', value), '非法标识')
    return value


def inside(root, name):
    root, rel = Path(root).resolve(), Path(name)
    require(not rel.is_absolute() and '..' not in rel.parts and rel.parts, '仅限根内相对路径')
    path = root / rel
    require(path.resolve() == path, f'拒绝软链 {name}')
    return path


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def manifest(root, names):
    result = {}
    for name in sorted(set(map(str, names))):
        path = inside(root, name)
        require(path.is_file() and path.stat().st_size, f'缺少有效文件 {name}')
        with path.open('rb') as f:
            result[name] = [path.stat().st_size, hashlib.file_digest(f, 'sha256').hexdigest()]
    return result


def atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False, encoding='utf8') as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


@contextlib.contextmanager
def locked(root, scope):
    path = inside(root, identifier(scope) + '.lock')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


class Ledger:
    """调用者持锁。断电留下的非完整末行从未提交，可安全截去。"""
    def __init__(self, path):
        self.path = Path(path)
        self.log = inside(self.path.parent, self.path.stem + '.events.jsonl')
        self.events = {}
        self.value = None
        if self.log.exists():
            with self.log.open('rb+') as f:
                while line := f.readline():
                    if not line.endswith(b'\n'):
                        f.truncate(f.tell() - len(line))
                        break
                    event = json.loads(line)
                    require(event['seq'] == len(self.events)+1 and event['key'] not in self.events,
                            '事件序号或键冲突')
                    self.events[event['key']] = event
                    self.value = event['snapshot']
        if self.path.exists():
            cached = json.loads(self.path.read_text())
            require(self.value is not None, '旧快照只读，必须显式迁移')
            require(0 < cached['seq'] <= len(self.events) and
                    cached == list(self.events.values())[cached['seq']-1]['snapshot'], '快照与日志不符')
        if self.value is not None and (not self.path.exists() or cached != self.value):
            atomic(self.path, self.value)

    def commit(self, key, action, value):
        if key in self.events:
            require(self.events[key]['action'] == action, '事件键冲突')
            return self.events[key]['snapshot']
        seq = len(self.events)+1
        snapshot = dict(value, seq=seq)
        event = dict(seq=seq, key=key, action=action, snapshot=snapshot)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.log.open('a', encoding='utf8') as f:
            f.write(json.dumps(event, ensure_ascii=False) + '\n')
            f.flush()
            os.fsync(f.fileno())
        atomic(self.path, snapshot)
        self.events[key] = event
        self.value = snapshot
        return snapshot
