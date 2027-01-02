"""Simulate the cases of a sweep with ngspice, skipping those that are already done."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import click

from simorc.case import DECK_FILE, DUT_FILE, Case, load_sweep, render_case, write_case
from simorc.config import Config, SimorcError, read_file, show

LOG_FILE = "sim.log"
RECORD_FILE = "case.json"  # written last, so a case without it never finished
TABLE_FILE = "results.csv"
FIRST_COLUMNS = ("case", "status", "seconds")
LAST_COLUMN = "error"

# ngspice often exits with 0 after these
LOG_ERROR = re.compile(r"\b(pp)?errors?\b|failed|singular|no such|checkvalid|doAnalyses|aborted", re.IGNORECASE)
NUMBER_TEXT = r"[-+]?[\d.]+(e[-+]?\d+)?"
LOG_HARMLESS = re.compile(
    # ngspice then tries another method, and prints an error if the last one fails too
    r"Warning: .*stepping failed"
    # a title, file or signal may have any name
    r"|(Circuit|Title):|(binary|ASCII) raw file "
    rf"|\s*[^\s:]+\s*=?\s*{NUMBER_TEXT}(\s+\w+\s*=\s*{NUMBER_TEXT})*\s*$",
    re.IGNORECASE,
)

INCLUDE = re.compile(
    r"""^[ \t]*\.(?P<command>inc|lib)\w*[ \t]+("(?P<double>[^"\n]*)"|'(?P<single>[^'\n]*)'|(?P<bare>[^\s;]+))"""
    r"""[ \t]*(?P<section>[^\s;$]*)""",
    re.IGNORECASE | re.MULTILINE,
)
SOURCEPATH = re.compile(r"^[ \t]*set(?:cs)?[ \t]+sourcepath[ \t]*=[ \t]*\(([^)\n]*)\)", re.IGNORECASE | re.MULTILINE)


def sweep_cases(path: Path) -> tuple[Config, Path, list[Case]]:
    """Render every case of a sweep. Returns the config, the results folder and the cases."""
    config, values = load_sweep(path)
    for name in (*FIRST_COLUMNS, LAST_COLUMN):
        if name in config.parameters:
            raise SimorcError(
                f"{show(config.path)}: a swept testbench can't have a parameter called `{name}`, "
                "which is a column of the results table. Rename it."
            )
    results = Path(path).absolute().parent.parent / "results" / Path(path).stem
    return config, results, [render_case(config, case) for case in values]


def case_folder(results: Path, number: int) -> Path:
    return results / f"case_{number:03d}"


def read_record(folder: Path) -> dict:
    """The case.json of a finished case, or {}."""
    try:
        return json.loads((folder / RECORD_FILE).read_bytes())
    except (OSError, ValueError):
        return {}


# ---- inputs


def find_spiceinit() -> Path | None:
    """The startup file ngspice will read. It also looks in the current folder first, but
    that is the temporary one."""
    for variable in ("SPICE_USERINIT_DIR", "HOME"):
        folder = os.environ.get(variable)
        for name in (".spiceinit", "spice.rc"):
            if folder and (Path(folder) / name).is_file():
                return Path(folder).absolute() / name
    return None


class Inputs:
    """Hashes everything that decides a case's result. Reads each file once."""

    def __init__(self) -> None:
        if not shutil.which("ngspice"):
            raise SimorcError("ngspice not found. Install it, or add its folder to PATH.")
        version = subprocess.run(["ngspice", "--version"], capture_output=True, stdin=subprocess.DEVNULL)
        spiceinit = find_spiceinit()
        startup = read_file(spiceinit, "ngspice startup file") if spiceinit else b""
        self.common = [_digest(version.stdout), _digest(startup)]
        # Folders where ngspice also looks for relative paths; PDKs set this
        self.sourcepath = [
            folder
            for match in SOURCEPATH.finditer(_text(startup))
            for folder in (os.path.expandvars(word.strip("'\"")) for word in match[1].split())
            if os.path.isabs(folder)
        ]
        self.files: dict[str, tuple[str, list[str]]] = {}  # path -> hash, paths it includes

    def hash(self, case: Case, config: Config) -> str:
        digests = [*self.common, _digest(_bytes(case.deck)), _digest(_bytes(case.netlist))]
        waiting = [*self._first_files(case.deck, config.template), *self._first_files(case.netlist, config.dut)]
        seen = set()
        while waiting:
            path = waiting.pop()
            if path not in seen:
                seen.add(path)
                digest, included = self._read(path)
                digests.append(digest)
                waiting += included
        return _digest("\n".join(digests).encode())

    def _first_files(self, text: str, source: Path) -> list[str]:
        """Files named in the deck or the netlist. A missing one is an error."""
        paths = []
        for command, name in _includes(text):
            if name == DUT_FILE:
                continue
            path = self._find(name, None)
            if not path:
                expanded = os.path.expandvars(name)
                if "$" in expanded:
                    reason = "the environment variable isn't set."
                elif os.path.isabs(expanded):
                    reason = "file not found."
                else:
                    reason = (
                        "ngspice runs in a temporary folder, so a relative path won't be found. "
                        'Use an absolute path or an environment variable, like "$PDK_ROOT/models.lib".'
                    )
                raise SimorcError(f"{show(source)}: `{command} {name}`: {reason}")
            paths.append(path)
        return paths

    def _read(self, path: str) -> tuple[str, list[str]]:
        if path not in self.files:
            try:
                data = Path(path).read_bytes()
            except OSError:  # ngspice will report it, if it needs the file
                self.files[path] = (f"missing {path}", [])
            else:
                folder = os.path.dirname(path)
                # ngspice opens the .include files of every .lib section, so sections don't matter
                included = [
                    self._find(name, folder) or os.path.join(folder, os.path.expandvars(name))
                    for _, name in _includes(_text(data))
                ]
                self.files[path] = (_digest(data), included)
        return self.files[path]

    def _find(self, name: str, folder: str | None) -> str | None:
        name = os.path.expandvars(name)
        folders = [folder] if folder else []
        if os.path.isabs(name):
            folders = [""]
        else:
            folders += self.sourcepath
        for start in folders:
            path = os.path.normpath(os.path.join(start, name))
            if os.path.isfile(path):
                return path
        return None


def _includes(text: str) -> list[tuple[str, str]]:
    """The (command, file name) of each `.include` and `.lib` that names a file."""
    found = []
    has_sections = None
    for match in INCLUDE.finditer(text):
        name = match["double"] or match["single"] or match["bare"] or ""
        command = ".include"
        if match["command"].lower() == "lib":
            command = ".lib"
            if not match["section"]:  # `.lib tt` starts a section, unless nothing ends one
                if has_sections is None:
                    has_sections = ".endl" in text.lower()
                if has_sections:
                    continue
        found.append((command, name))
    return found


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _bytes(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")


def _text(data: bytes) -> str:
    return data.decode("utf-8", "surrogateescape")


# ---- one case


def find_error(log: str) -> str:
    """The first line of an ngspice log that means the results can't be trusted, or ""."""
    for number, line in enumerate(log.splitlines(), 1):
        if LOG_ERROR.search(line) and not LOG_HARMLESS.match(line):
            return f"{LOG_FILE}:{number}: {line.strip()}"
    return ""


def _run_ngspice(folder: Path, timeout: float, stop: threading.Event) -> str:
    """Simulate the deck in `folder`. Returns the reason if it failed."""
    environment = dict(os.environ)
    if environment.get("SPICE_USERINIT_DIR"):
        environment["SPICE_USERINIT_DIR"] = os.path.abspath(environment["SPICE_USERINIT_DIR"])
    before = {path.name for path in folder.iterdir()} | {LOG_FILE}
    with open(folder / LOG_FILE, "wb") as log:
        # In its own session Ctrl-C doesn't reach ngspice, which would stop early and exit with 0
        process = subprocess.Popen(
            ["ngspice", "-b", DECK_FILE],
            cwd=folder,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        end = time.monotonic() + timeout
        timed_out = False
        while process.poll() is None:
            try:
                process.wait(0.2)
            except subprocess.TimeoutExpired:
                timed_out = time.monotonic() > end
                if timed_out or stop.is_set():
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()

    if timed_out:
        return f"stopped after {timeout:g} s (--timeout)"
    error = find_error((folder / LOG_FILE).read_text("utf-8", "replace"))
    if error:
        return error
    if process.returncode:
        return f"ngspice exited with {process.returncode}, see {LOG_FILE}"
    outputs = [path for path in folder.iterdir() if path.name not in before]
    if not any(path.is_dir() or path.stat().st_size for path in outputs):
        return "the deck wrote no output file, for example with `write ac.raw`"
    return ""


def load_normalizer():
    try:
        import sim_normalizer
    except ImportError as error:
        raise SimorcError(
            f"can't read ngspice's .raw and .op files without the `sim_normalizer` package ({error}). "
            "It isn't published yet; put its `src` folder on PYTHONPATH."
        ) from None
    return sim_normalizer


def _convert(folder: Path) -> str:
    """Replace each .raw and .op file by an HDF5 file. Returns the reason if that failed."""
    for path in sorted([*folder.glob("*.raw"), *folder.glob("*.op")]):
        try:
            normalizer = load_normalizer()
            if path.suffix == ".raw":
                normalizer.normalize(path, path.with_suffix(".h5"), backend="ngspice")
            else:
                normalizer.write_op_hdf5(normalizer.parse_op(path), folder / f"{path.name}.h5", path.name)
        except SimorcError as error:
            return error.message
        except Exception as error:  # whatever is wrong with this file, the other cases go on
            return f"can't convert {path.name}: {error}"
        path.unlink()
    return ""


def _simulate(
    case: Case, config: Config, folder: Path, inputs: str, timeout: float, stop: threading.Event
) -> str | None:
    """Simulate one case and save it. Returns the reason if it failed, or None if stopped."""
    if stop.is_set():
        return None
    with tempfile.TemporaryDirectory(prefix="simorc_") as temporary:
        work = Path(temporary) / folder.name
        write_case(case, config, work)
        start = time.monotonic()
        error = _run_ngspice(work, timeout, stop)
        seconds = time.monotonic() - start
        if stop.is_set():
            return None
        error = error or _convert(work)
        if folder.exists():
            shutil.rmtree(folder)
        shutil.copytree(work, folder)
    record = {
        "inputs": inputs,
        "error": error,
        "seconds": round(seconds, 3),
        "parameters": case.parameters,
        "device_values": case.device_values,
    }
    (folder / RECORD_FILE).write_bytes(json.dumps(record, indent=2).encode())
    return error


# ---- the sweep


def _reuse(results: Path, hashes: list[str]) -> set[int]:
    """The numbers of the cases that are already done.

    A changed sweep file gives cases new numbers, so finished ones are moved to their new folder.
    """
    done = {}
    for path in sorted(results.glob(f"*/{RECORD_FILE}")):
        record = read_record(path.parent)
        if record.get("inputs") and not record.get("error"):
            done[path.parent] = record["inputs"]

    wanted = {number: case_folder(results, number) for number in range(1, len(hashes) + 1)}
    ready = {number for number, folder in wanted.items() if done.get(folder) == hashes[number - 1]}
    in_place = {wanted[number] for number in ready}
    free = {inputs: folder for folder, inputs in done.items() if folder not in in_place}
    moved = {}
    for number in wanted:
        old = free.pop(hashes[number - 1], None) if number not in ready else None
        if old:  # in two steps, because the new folder may be another case's old one
            moved[number] = old.rename(results / f"moving_{uuid.uuid4().hex}")
    for number, folder in moved.items():
        if wanted[number].exists():
            shutil.rmtree(wanted[number])
        folder.rename(wanted[number])
    return ready | set(moved)


def simulate_sweep(path: Path, jobs: int, force: bool, timeout: float) -> None:
    """Simulate every case that isn't done yet. Failures are in each case's record."""
    config, results, cases = sweep_cases(path)
    inputs = Inputs()
    hashes = [inputs.hash(case, config) for case in cases]
    if any(re.search(r"\w\.(raw|op)\b", case.deck) for case in cases):
        load_normalizer()  # fail now rather than after the first simulation

    try:
        (results / TABLE_FILE).unlink(missing_ok=True)  # an interrupted run must not leave an old table
        ready = set() if force else _reuse(results, hashes)
        if ready:
            click.echo(f"{len(ready)} of {len(cases)} cases are already done")
        stop = threading.Event()
        with ThreadPoolExecutor(jobs) as pool:
            try:
                futures = {
                    pool.submit(
                        _simulate, case, config, case_folder(results, number), hashes[number - 1], timeout, stop
                    ): number
                    for number, case in enumerate(cases, 1)
                    if number not in ready
                }
                for count, future in enumerate(as_completed(futures), 1):
                    state = "failed" if future.result() else "simulated"
                    click.echo(f"[{count}/{len(futures)}] {case_folder(results, futures[future]).name} {state}")
            except BaseException:  # Ctrl-C, or a case that can't be saved
                stop.set()
                pool.shutdown(wait=False, cancel_futures=True)
                click.echo("stopping; run the same command again to continue", err=True)
                raise
    except OSError as error:
        raise SimorcError(f"{show(error.filename or results)}: can't save the results: {error.strerror}.") from None
