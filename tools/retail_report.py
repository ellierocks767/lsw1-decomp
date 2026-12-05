"""Check the objdiff report against the current checkout's retail build graph."""
import subprocess
from pathlib import Path

TARGET = Path("build/GL5E4F/report.json")


def problem(root: Path) -> str | None:
    """Return the reason to rebuild, or None when Ninja considers the report current."""
    if not (root / TARGET).is_file():
        return f"missing {TARGET}"
    try:
        result = subprocess.run(["ninja", "-n", str(TARGET)], cwd=root, capture_output=True,
                                text=True, timeout=15, check=True)
    except subprocess.CalledProcessError as exc:
        return f"cannot check {TARGET}: {exc.stderr.strip() or exc}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"cannot check {TARGET}: {exc}"
    if result.stdout.strip() != "ninja: no work to do.":
        return f"stale {TARGET} (Ninja has pending build steps)"
    return None
