"""Windows LPAC already gives each job an exclusive temporary directory.

CPython's Windows os.mkdir(..., 0700) requests a new user/admin DACL,
which LPAC denies. tempfile then retries PermissionError as a collision.
Inherit the private directory's ACL in this one case. Leave os untouched.
"""
import os
from pathlib import Path
import tempfile


class _TemporaryFiles:
    def __getattr__(self, name):
        return getattr(os, name)

    @staticmethod
    def mkdir(path, mode=0o777, *, dir_fd=None):
        try:
            return os.mkdir(path, mode, dir_fd=dir_fd)
        except PermissionError as error:
            if (error.winerror != 5 or dir_fd is not None or mode != 0o700
                    or Path(os.fsdecode(path)).parent.resolve(strict=True) != _private):
                raise
            return os.mkdir(path)


_private = Path(os.environ["TEMP"]).resolve(strict=True)
if _private.name == ".runtime" and _private == Path(os.environ["CODEX_HOME"]):
    tempfile._os = _TemporaryFiles()
