"""Compile and score permute_setup.py directories inside decomp-permuter's workers.

Without this, every candidate starts bash for compile.sh and a Python interpreter for
permute_objdump.py. The permuter calls `install` through its `toml` import (this directory is
on PYTHONPATH under permute_setup.py --run and sweep_permute.py). Commands of any other
directory, and any failure here, take the permuter's own path.
"""
import contextlib
import io
import json
import multiprocessing
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
_metas: dict[Path, dict] = {}


def _meta(directory: Path) -> dict:
    if directory not in _metas:
        _metas[directory] = json.loads((directory / "permute.json").read_text())
    return _metas[directory]


def install() -> None:
    import src.compiler
    import src.objdump
    if getattr(src.objdump.subprocess, "lsw1", False):
        return
    sys.path.insert(1, str(TOOLS))
    # The permuter is written for fork (src/main.py). Python 3.14 defaults to forkserver, whose
    # workers would start without this module, the parsed base and the warm caches.
    multiprocessing.set_start_method("fork", force=True)
    original = src.compiler.Compiler.compile

    def compile(self, source: str, *, show_errors: bool = False):
        directory = Path(self.compile_cmd).resolve().parent
        try:
            fast = _meta(directory).get("in_process")
        except (OSError, ValueError):
            fast = False
        if not fast or self.debug_mode:
            return original(self, source, show_errors=show_errors)
        import permute_setup
        import prodg_cc
        with tempfile.NamedTemporaryFile(prefix="permuter", suffix=".o", delete=False) as f:
            obj = Path(f.name)
        try:
            with tempfile.TemporaryDirectory(prefix="permuter_") as tmp:
                path = Path(tmp) / "candidate.c"
                path.write_text(source)
                permute_setup.compile_in_process(path, path.with_suffix(".o"))
                obj.write_bytes(path.with_suffix(".o").read_bytes())
        except prodg_cc.CompileError:
            obj.unlink(missing_ok=True)
            if show_errors or self.show_errors:
                return original(self, source, show_errors=show_errors)  # prints them
            return None
        except BaseException:
            obj.unlink(missing_ok=True)
            raise
        return str(obj)

    class Subprocess:
        """`subprocess` for src.objdump, with permute_objdump.py's commands answered here."""
        lsw1 = True

        def __getattr__(self, name):
            return getattr(subprocess, name)

        @staticmethod
        def check_output(cmd, *args, **kwargs):
            if len(cmd) == 5 and cmd[2] == "--dir" and Path(cmd[1]) == TOOLS / "permute_objdump.py":
                import permute_objdump
                import verify_fn
                directory, obj = Path(cmd[3]), Path(cmd[4]).resolve()
                try:
                    with contextlib.redirect_stderr(io.StringIO()):
                        return permute_objdump.dump(_meta(directory), obj,
                                                    obj == (directory / "target.o").resolve()).encode()
                except (verify_fn.ToolError, ValueError, OSError):
                    pass  # let the script report it
            return subprocess.check_output(cmd, *args, **kwargs)

    src.compiler.Compiler.compile = compile
    src.objdump.subprocess = Subprocess()
