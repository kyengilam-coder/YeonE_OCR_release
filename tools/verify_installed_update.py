"""Update a test installation with a real Setup through the updater's own helper, as the installed edition does. Windows only.

verify_installed_update.py --app FOLDER --setup SETUP --version 1.2.3 --output FOLDER"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from yeone_ocr import updater as U


def end_programs(folder: Path) -> None:
    """End what the test itself started in its own folder."""
    script = ("$inside = $args[0]; Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith($inside, [StringComparison]::OrdinalIgnoreCase) } | "
              "ForEach-Object { Stop-Process -Id $_.Id -Force; [void]$_.WaitForExit(10000) }")
    subprocess.run([str(U._powershell()), "-NoProfile", "-NonInteractive", "-Command", f"& {{{script}}} '{str(folder).replace(chr(39), chr(39) * 2)}\\'"], check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("--app", "--setup", "--output"):
        parser.add_argument(name, type=Path, required=True)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    app, output = args.app.resolve(), args.output.resolve()
    target = app / "YeonE_OCR.exe"
    job = output / ("install-" + "a" * 32); job.mkdir(parents=True)
    setup = output / args.version / U.setup_name(args.version); setup.parent.mkdir()
    shutil.copyfile(args.setup, setup)                       # the helper removes the file it has installed
    sha256, size = U._hash_file(setup)
    tag = f"v{args.version}"
    info = U.UpdateInfo(args.version, f"{U.RELEASE_ROOT}/tag/{tag}", "", f"{U.RELEASE_ROOT}/download/{tag}/{setup.name}", sha256, size)
    U._validate_info(info)
    parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        U._start_helper(job, U._SETUP_SCRIPT, U.setup_configuration(target, setup, info, parent.pid, U._process_started(parent.pid), notify=False))
        deadline = time.monotonic() + 600
        while job.exists() and not (job / "error.txt").exists() and time.monotonic() < deadline:
            time.sleep(1)
        error = (job / "error.txt").read_text(encoding="utf-8-sig") if (job / "error.txt").exists() else ""
        ok = not error and not job.exists() and not setup.exists() and target.is_file()
        print(json.dumps({"ok": ok, "error": error, "version": args.version}, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        parent.wait(timeout=30)
        end_programs(app)


if __name__ == "__main__":
    raise SystemExit(main())
