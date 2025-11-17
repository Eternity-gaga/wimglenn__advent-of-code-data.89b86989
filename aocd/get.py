from __future__ import annotations

import datetime
import os
import re
import traceback
from logging import getLogger
from logging import Logger

from ._ipykernel import get_ipynb_path
from .exceptions import AocdError
from .exceptions import PuzzleLockedError
from .models import default_user
from .models import Puzzle
from .models import User
from .utils import AOC_TZ
from .utils import blocker


log: Logger = getLogger(__name__)


def get_data(
    session: str | None = None,
    day: int | None = None,
    year: int | None = None,
    block: bool = False,
) -> str:
    """
    Get data for day (1-25) and year (2015+).
    User's session cookie (str) is needed - puzzle inputs differ by user.
    If `block` is True and the puzzle is still locked, will wait until unlock
    before returning data.
    """
    puzzle = get_puzzle(session, day, year, block)
    return puzzle.input_data


def get_puzzle(
    session: str | None = None,
    day: int | None = None,
    year: int | None = None,
    block: bool = False,
) -> Puzzle:
    """
    Get puzzle for day (1-25) and year (2015+).
    User's session cookie (str) is needed - puzzle inputs differ by user.
    If `block` is True and the puzzle is still locked, will wait until unlock
    before returning puzzle.
    """
    if session is None:
        user = default_user()
    else:
        user = User(token=session)
    if day is None:
        day = current_day()
        log.info("current day=%s", day)
    if year is None:
        year = most_recent_year()
        log.info("most recent year=%s", year)
    puzzle = Puzzle(year=year, day=day, user=user)
    try:
        puzzle.input_data
    except PuzzleLockedError:
        if not block:
            raise
        q = block == "q"
        blocker(quiet=q, until=(year, day))
        return puzzle
    else:
        return puzzle


def most_recent_year() -> int:
    """
    This year, if it's December.
    The most recent year, otherwise.
    Note: Advent of Code started in 2015
    """
    aoc_now = datetime.datetime.now(tz=AOC_TZ)
    year = aoc_now.year
    if aoc_now.month < 12:
        year -= 1
    if year < 2015:
        raise AocdError("Time travel not supported yet")
    return year


def current_day() -> int:
    """
    Most recent day, if it's during the Advent of Code. Happy Holidays!
    Day 1 is assumed, otherwise.
    """
    aoc_now = datetime.datetime.now(tz=AOC_TZ)
    if aoc_now.month != 12:
        log.warning("current_day is only available in December (EST)")
        return 1
    day = min(aoc_now.day, 25)
    return day


def get_day_and_year() ->tuple[int, int | None]:
    """
    Returns tuple (day, year).

    Here be dragons!

    The correct date is determined with introspection of the call stack, first
    finding the filename of the module from which ``aocd`` was imported.

    This means your filenames should be something sensible, which identify the
    day and year unambiguously. The examples below should all parse correctly,
    because they have unique digits in the file path that are recognisable as
    AoC years (2015+) or days (1-25).

    A filename like ``problem_one.py`` will not work, so don't do that. If you
    don't like weird frame hacks, just use the ``aocd.get_data()`` function
    directly instead and have a nice day!
    """
    stack = traceback.extract_stack()
    day = None
    year = None
    
    # Look through the stack frames to find the importing module
    for frame in reversed(stack):
        filename = frame.filename
        if "aocd" in filename.lower():
            continue  # skip frames from aocd itself
        
        # Search for day (1-25) and year (2015+)
        day_match = re.search(r'(?<!\d)([1-9]|1\d|2[0-5])(?!\d)', filename)
        year_match = re.search(r'(?<!\d)(20(1[5-9]|[2-9]\d))(?!\d)', filename)
        
        if day_match:
            day = int(day_match.group(1))
        if year_match:
            year = int(year_match.group(1))
        
        if day is not None:
            break
    
    if day is None:
        day = current_day()
    
    return (day, year)
