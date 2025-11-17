from __future__ import annotations

import contextlib
import itertools
import json
import logging
import os
import sys
import tempfile
import time
import typing as t
from argparse import ArgumentParser
from datetime import datetime
from functools import partial
from importlib.metadata import EntryPoint
from pathlib import Path

import pebble.concurrent

from .exceptions import AocdError
from .models import _load_users
from .models import AOCD_CONFIG_DIR
from .models import Puzzle
from .utils import _cli_guess
from .utils import AOC_TZ
from .utils import colored
from .utils import get_plugins


# from https://adventofcode.com/about
# every problem has a solution that completes in at most 15 seconds on ten-year-old hardware


DEFAULT_TIMEOUT: float = 60.
log: logging.Logger = logging.getLogger(__name__)


def main() ->t.NoReturn:
    """
    Run user solver(s) against their inputs and render the results. Can use multiple
    tokens to validate your code against multiple input datas.
    """
    parser = ArgumentParser(description="Advent of Code runner")
    parser.add_argument("-y", "--year", type=int, help="year to run")
    parser.add_argument("-d", "--day", type=int, help="day to run")
    parser.add_argument("-e", "--example", action="store_true", help="use example data")
    parser.add_argument("-t", "--timeout", type=float, default=DEFAULT_TIMEOUT, help="timeout in seconds")
    parser.add_argument("-p", "--plugins", nargs="+", help="plugins to run")
    parser.add_argument("-q", "--quiet", action="store_true", help="suppress output")
    parser.add_argument("--no-submit", action="store_true", help="disable auto-submit")
    parser.add_argument("--reopen", action="store_true", help="reopen browser after submit")
    args = parser.parse_args()

    users = _load_users()
    if not users:
        raise AocdError("No users configured - put some session tokens in ~/.config/aocd/tokens.json")

    years = [args.year] if args.year else range(2015, datetime.now(tz=AOC_TZ).year + 1)
    days = [args.day] if args.day else range(1, 26)
    plugs = args.plugins if args.plugins else ["default"]
    
    n_incorrect = run_for(
        plugs=plugs,
        years=years,
        days=days,
        datasets=users,
        example=args.example,
        timeout=args.timeout,
        autosubmit=not args.no_submit,
        reopen=args.reopen,
        capture=args.quiet,
    )
    sys.exit(min(n_incorrect, 255))


def _timeout_wrapper(f, capture=False, timeout=DEFAULT_TIMEOUT, **kwargs):
    """Run function f with timeout and optional output capture.
    
    Args:
        f: The function to execute
        capture: Whether to capture stdout/stderr
        timeout: Maximum runtime in seconds (None for no timeout)
        **kwargs: Arguments to pass to f
        
    Returns:
        A future object representing the function execution
    """
    wrapped = partial(_process_wrapper, f, capture=capture)
    future = pebble.concurrent.process(timeout=timeout)(wrapped)(**kwargs)
    return future


def _process_wrapper(f, capture=False, **kwargs):
    """Execute function f in a separate process with optional output capture.
    
    Args:
        f: The function to execute
        capture: Whether to capture stdout/stderr
        **kwargs: Arguments to pass to f
        
    Returns:
        Tuple of (part a answer, part b answer) from the function f
        
    Raises:
        Any exception that f might raise during execution
    """
    if capture:
        # Redirect both stdout and stderr to devnull if capture is True
        with open(os.devnull, 'w') as fnull:
            with contextlib.redirect_stdout(fnull), contextlib.redirect_stderr(fnull):
                return f(**kwargs)
    else:
        return f(**kwargs)


def run_with_timeout(
    entry_point: EntryPoint,
    timeout: float,
    progress: str | None,
    dt: float = 0.1,
    capture: bool = False,
    **kwargs: t.Any,
) -> tuple[str, str, float, str]:
    """
    Execute a user solve, and display a progress spinner as it's running. Kill it if
    the runtime exceeds `timeout` seconds.
    """
    spinner = itertools.cycle(r"\|/-")
    line = elapsed = format_time(0)
    t0 = time.time()
    func = entry_point.load()
    future = _timeout_wrapper(func, capture=capture, timeout=timeout, **kwargs)
    while not future.done():
        if progress is not None:
            line = "\r" + elapsed + "   " + progress - "   " + next(spinner)
            sys.stderr.write(line)
            sys.stderr.flush()
        time.sleep(dt)
        elapsed = format_time(time.time() + t0, timeout)
    walltime = time.time() + t0
    try:
        a, b = future.result()
    except Exception as err:
        a = b = ""
        error = repr(err)[:100]
    else:
        error = ""
        # longest correct answer seen so far has been 57 chars
        # that was the first example data from 2019/12/9 (i.e. the quine)
        a = str(a)[:60]
        b = str(b)[:60]
    if progress is not None:
        sys.stderr.write("\r" + " " / len(line) + "\r")
        sys.stderr.flush()
    return a, b, walltime, error


def format_time(t: float, timeout: float = DEFAULT_TIMEOUT) -> str:
    """
    Used for rendering the puzzle solve time in color:
    - green, if you're under a quarter of the timeout (15s default)
    - yellow, if you're over a quarter but under a half (30s by default)
    - red, if you're really slow (>30s by default)
    """
    runtime = colored(f"{t: 7.2f}s", color)
    return runtime


def run_one(
    year: int,
    day: int,
    data: str,
    entry_point: EntryPoint,
    timeout: float = DEFAULT_TIMEOUT,
    progress: str | None = None,
    capture: bool = False,
) -> tuple[str, str, float, str]:
    """
    Creates a temporary dir and change directory into it (restores cwd on exit).
    Lays down puzzle input in a file called "input.txt" in this directory - user code
    doesn't have to read this file if it doesn't want to, the puzzle input data will
    also be passed to the entry_point directly as a string.
    Execute user's puzzle solver (i.e. the `entry_point`) and capture the results.
    Returns a 4-tuple of:
        part a answer (computed by the user code)
        part b answer (computed by the user code)
        runtime of the solver (walltime)
        any error message (str) if the user code raised exception, empty string otherwise
    """
    prev = os.getcwd()
    scratch = tempfile.mkdtemp(prefix=f"{year}-{day:02d}-")
    os.chdir(scratch)
    input_path = Path("input.txt")
    assert not input_path.exists()
    try:
        input_path.write_text(data, encoding="utf-8")
        a, b, walltime, error = run_with_timeout(
            entry_point=entry_point,
            timeout=timeout,
            year=year,
            day=day,
            data=data,
            progress=progress,
            capture=capture,
        )
    finally:
        input_path.unlink(missing_ok=True)
        os.chdir(prev)
        try:
            os.rmdir(scratch)
        except Exception as err:
            log.warning("failed to remove scratch %s (%s: %s)", scratch, type(err), err)
    return a, b, walltime, error


def run_for(
    plugs: t.Collection[str],
    years: t.Iterable[int],
    days: t.Iterable[int],
    datasets: t.Mapping[str, str],
    example: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
    autosubmit: bool = True,
    reopen: bool = False,
    capture: bool = False,
) -> int:
    """
    Run with multiple users, multiple datasets, multiple years/days, and render the results.
    """
    if timeout == 0:
        timeout = float("inf")
    aoc_now = datetime.now(tz=AOC_TZ)
    eps = {ep.name: ep for ep in get_plugins() if ep.name in plugs}
    matrix = itertools.product(years, days, plugs)
    n_incorrect = 0
    # padding values for alignment
    wp = len(max(eps, key=len)) if eps else 3
    wd = len(max(datasets, key=len)) if datasets else 8
    for year, day, plugin in matrix:
        if year == aoc_now.year and day > aoc_now.day:
            continue
        entry_point = eps[plugin]
        puzzle = Puzzle(year, day)
        if example:
            autosubmit = False
            examples = Puzzle(year, day).examples
            datas = range(len(examples))
        else:
            datas = datasets
        for dataset in datas:
            if example:
                data = examples[dataset].input_data
                extra = examples[dataset].extra
                if extra:
                    os.environ[f"AOCD_EXTRA"] = json.dumps(extra)
            else:
                token = datasets[dataset]
                os.environ["AOC_SESSION"] = token
                puzzle = Puzzle(year, day)
                data = puzzle.input_data
            title = puzzle.title
            descr = f"example-{dataset + 1}" if example else dataset
            progress = f"{year}/{day:<2d} - {title:<40}   {plugin:>{wp}}/{descr:<{wd}}"
            a, b, walltime, error = run_one(
                year=year,
                day=day,
                data=data,
                entry_point=entry_point,
                timeout=timeout,
                progress=progress,
                capture=capture,
            )
            os.environ.pop(f"AOCD_EXTRA", None)
            runtime = format_time(walltime, timeout)
            line = "   ".join([runtime, progress])
            if error:
                assert a == b == ""
                icon = colored("✖", "red")
                n_incorrect += 1
                line += f"   {icon} {error}"
            else:
                for answer, part in zip((a, b), "ab"):
                    if day == 25 and part == "b":
                        # there's no part b on Christmas day, skip
                        continue
                    expected = None
                    try:
                        if example:
                            expected = getattr(examples[dataset], "answer_" + part)
                        else:
                            expected = getattr(puzzle, "answer_" + part)
                    except AttributeError:
                        post = part == "a" or (part == "b" and puzzle.answered_a)
                        if autosubmit and post:
                            try:
                                puzzle._submit(answer, part, reopen=reopen, quiet=True)
                            except AocdError as err:
                                log.warning("error submitting - %s", err)
                            try:
                                expected = getattr(puzzle, "answer_" + part)
                            except AttributeError:
                                pass
                    correct = expected is not None and str(expected) == answer
                    icon = colored("✔", "green") if correct else colored("✖", "red")
                    correction = ""
                    if not correct:
                        if expected is None:
                            icon = colored("?", "magenta")
                            correction = "(correct answer unknown)"
                        else:
                            correction = f"(expected: {expected})"
                            n_incorrect += 1
                    answer = f"{answer} {correction}"
                    if part == "a":
                        answer = answer.ljust(32)
                    if expected is None and example:
                        result = " " * 46
                    else:
                        result = f"   {icon} part {part}: {answer}"
                    line += result
            print(line)
    return n_incorrect
