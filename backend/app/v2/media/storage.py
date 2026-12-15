from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile
from dataclasses import dataclass
from contextlib import suppress
from typing import Protocol

from app.v2.core.errors import fail


_ASSET_KEY = re.compile(r'families/[1-9][0-9]*/([0-9a-f]{2})/([0-9a-f]{64})\.jpg')


def is_upload_temporary(key: str) -> bool:
    """Reserved staging names, never valid asset keys or backup inputs."""
    return bool(re.fullmatch(r'families/[1-9][0-9]*/[0-9a-f]{2}/\.upload-[A-Za-z0-9_-]+', key))


def _scan_error(error):
    # os.walk otherwise silently drops unreadable subdirectories.
    raise error


class PrivateStorage(Protocol):
    def put(self, family_id: int, digest: str, content: bytes) -> str: ...
    def put_tracked(self, family_id: int, digest: str, content: bytes) -> tuple[str, bool]: ...
    def get(self, object_key: str) -> bytes: ...
    def delete(self, object_key: str) -> bool: ...
    def size(self, object_key: str) -> int: ...
    def objects(self, *, family_id: int | None = None): ...
    def delete_snapshot(self, snapshot: StoredObject, *, older_than: float) -> bool: ...
    def check_writable(self) -> bool: ...


@dataclass(frozen=True)
class StoredObject:
    object_key: str
    family_id: int
    size_bytes: int
    modified_at: float
    inode: int
    device: int


class FileStorage:
    """Private development storage; HTTP access must pass the asset ACL route.

    Construct with FileStorage(settings.private_storage_dir). Never mount this root as a
    public static directory. Storage keys are server-generated, family-scoped.
    """

    def __init__(self, root):
        if Path(root).is_symlink():
            fail(422, 'INVALID_ASSET_KEY', '照片存储标识无效')
        self.root = Path(root).resolve()

    def _path(self, object_key: str, *, allow_temporary=False) -> Path:
        match = _ASSET_KEY.fullmatch(object_key)
        asset = match and match[1] == match[2][:2]
        if not asset and not (allow_temporary and is_upload_temporary(object_key)):
            fail(422, 'INVALID_ASSET_KEY', '照片存储标识无效')
        path = self.root
        if path.is_symlink():
            fail(422, 'INVALID_ASSET_KEY', '照片存储标识无效')
        for part in Path(object_key).parts:
            path /= part
            # A link into a different family is unsafe even when its target is
            # inside the same storage root. Keys must retain their own scope.
            if path.is_symlink():
                fail(422, 'INVALID_ASSET_KEY', '照片存储标识无效')
        path = path.resolve()
        if not path.is_relative_to(self.root):
            fail(422, 'INVALID_ASSET_KEY', '照片存储标识无效')
        return path

    def put(self, family_id: int, digest: str, content: bytes) -> str:
        return self.put_tracked(family_id, digest, content)[0]

    def put_tracked(self, family_id: int, digest: str, content: bytes) -> tuple[str, bool]:
        """Return the key and whether this operation published a new file."""
        if type(family_id) is not int or family_id <= 0 or not re.fullmatch(r'[0-9a-f]{64}', digest):
            fail(422, 'INVALID_ASSET_KEY', '照片存储标识无效')
        if hashlib.sha256(content).hexdigest() != digest:
            fail(422, 'INVALID_ASSET_HASH', '照片校验失败，请重新上传')
        key = f'families/{family_id}/{digest[:2]}/{digest}.jpg'
        path = self._path(key)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        parent = self.root
        for part in Path(key).parts[:-1]:
            parent /= part
            parent.mkdir(exist_ok=True, mode=0o700)
            if not parent.resolve().is_relative_to(self.root):
                fail(422, 'INVALID_ASSET_KEY', '照片存储标识无效')
        path = self._path(key)
        # Publish a fully written 0600 file without replacing another writer's
        # asset. Same-family equal hashes refer to these exact verified bytes.
        fd, temporary = tempfile.mkstemp(prefix='.upload-', dir=path.parent)
        created = False
        try:
            with os.fdopen(fd, 'wb') as file:
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
            try:
                os.link(temporary, path)
                created = True
            except FileExistsError:
                if self.get(key) != content:
                    fail(409, 'ASSET_STORAGE_CONFLICT', '照片存储校验不一致，请联系管理员')
        finally:
            Path(temporary).unlink(missing_ok=True)
        return key, created

    def get(self, object_key: str) -> bytes:
        path = self._path(object_key)
        try:
            return path.read_bytes()
        except FileNotFoundError:
            fail(404, 'ASSET_NOT_FOUND', '照片不存在或暂时无法读取')

    def size(self, object_key: str) -> int:
        return self._path(object_key).stat().st_size

    def delete(self, object_key: str) -> bool:
        """Delete only a validated, family-scoped path; never follow links."""
        return self._unlink(object_key, allow_temporary=False)

    def _unlink(self, object_key: str, *, allow_temporary: bool) -> bool:
        path = self._path(object_key, allow_temporary=allow_temporary)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        return True

    def objects(self, *, family_id=None):
        """Enumerate assets and interrupted uploads without following links."""
        if self.root.is_symlink():
            fail(422, 'INVALID_ASSET_KEY', '照片存储标识无效')
        start = self.root
        if family_id is not None:
            if type(family_id) is not int or family_id <= 0:
                fail(422, 'INVALID_ASSET_KEY', '照片存储标识无效')
            for part in ('families', str(family_id)):
                start /= part
                if start.is_symlink():
                    fail(422, 'INVALID_ASSET_KEY', '照片存储标识无效')
        try:
            start.lstat()
        except FileNotFoundError:
            # The first upload creates the family directory.
            return
        for folder, directories, filenames in os.walk(start, followlinks=False, onerror=_scan_error):
            directories[:] = sorted(d for d in directories if not (Path(folder) / d).is_symlink())
            for name in sorted(filenames):
                path = Path(folder) / name
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    # A concurrent upload may have already unlinked its temporary name.
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                key = path.relative_to(self.root).as_posix()
                if not (_ASSET_KEY.fullmatch(key) or is_upload_temporary(key)):
                    continue
                self._path(key, allow_temporary=True)
                yield StoredObject(key, int(key.split('/')[1]), info.st_size,
                                   info.st_mtime, info.st_ino, info.st_dev)

    def delete_snapshot(self, snapshot: StoredObject, *, older_than: float) -> bool:
        """Fence GC against a file replaced or touched since its initial scan."""
        path = self._path(snapshot.object_key, allow_temporary=True)
        try:
            info = path.stat(follow_symlinks=False)
        except FileNotFoundError:
            return False
        if (info.st_ino, info.st_dev, info.st_mtime, info.st_size) != (
                snapshot.inode, snapshot.device, snapshot.modified_at, snapshot.size_bytes):
            return False
        if info.st_mtime > older_than:
            return False
        return self._unlink(snapshot.object_key, allow_temporary=True)

    def check_writable(self) -> bool:
        """Probe private creation and removal, leaving no persistent object."""
        if self.root.is_symlink():
            return False
        temporary = None
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, temporary = tempfile.mkstemp(prefix='.health-', dir=self.root)
            with os.fdopen(fd, 'wb') as file:
                file.write(b'probe')
                file.flush()
                os.fsync(file.fileno())
            Path(temporary).unlink()
            return True
        except OSError:
            return False
        finally:
            if temporary is not None:
                with suppress(OSError):
                    Path(temporary).unlink(missing_ok=True)
