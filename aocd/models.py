from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sys
import time
import typing as t
import webbrowser
from datetime import datetime
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from functools import cache
from functools import cached_property
from importlib.metadata import entry_points
from itertools import count
from pathlib import Path
from textwrap import dedent

from . import examples
from .examples import Example
from .exceptions import AocdError
from .exceptions import DeadTokenError
from .exceptions import ExampleParserError
from .exceptions import PuzzleLockedError
from .exceptions import PuzzleUnsolvedError
from .exceptions import UnknownUserError
from .types import AnswerValue
from .types import PuzzlePart
from .types import PuzzleStats
from .types import Submission
from .utils import _ensure_intermediate_dirs
from .utils import _get_soup
from .utils import AOC_TZ
from .utils import atomic_write_file
from .utils import colored
from .utils import get_owner
from .utils import get_plugins
from .utils import http


log: logging.Logger = logging.getLogger(__name__)


AOCD_DATA_DIR = Path(os.environ.get("AOCD_DIR", Path("~", ".config", "aocd")))
AOCD_DATA_DIR = AOCD_DATA_DIR.expanduser()
AOCD_CONFIG_DIR = Path(os.environ.get("AOCD_CONFIG_DIR", AOCD_DATA_DIR)).expanduser()
URL = "https://adventofcode.com/{year}/day/{day}"


class User:
    _token2id = None

    def __init__(self, token: str) -> None:
        self.token = token
        self._owner = "unknown.unknown.0"

    @classmethod
    def from_id(cls, id: str) -> User:
        users = _load_users()
        if id not in users:
            raise UnknownUserError(f"User with id '{id}' is not known")
        user = cls(users[id])
        user._owner = id
        return user

    @property
    def id(self) -> str:
        """
        User's token might change (they expire eventually) but the id found on AoC's
        settings page for a logged-in user is as close as we can get to a primary key.
        This id is used to key the cache, so that your caches aren't unnecessarily
        invalidated when being issued a new token. That is, scraping a user id allows
        for aocd's caches to persist beyond multiple logout/logins.
        """
        path = AOCD_CONFIG_DIR / "token2id.json"
        if User._token2id is None:
            try:
                User._token2id = json.loads(path.read_text(encoding="utf-8"))
                log.debug("loaded user id memo from %s", path)
            except FileNotFoundError:
                User._token2id = {}
        if self.token not in User._token2id:
            log.debug("token not found in memo, attempting to determine user id")
            owner = get_owner(self.token)
            log.debug("got owner=%s, adding to memo", owner)
            User._token2id[self.token] = owner
            _ensure_intermediate_dirs(path)
            txt = json.dumps(User._token2id, sort_keys=True, indent=2)
            path.write_text(txt, encoding="utf-8")
        else:
            owner = User._token2id[self.token]
        if self._owner == "unknown.unknown.0":
            self._owner = owner
        return owner

    def __str__(self) -> str:
        return f"<{type(self).__name__} {self._owner} (token=...{self.token[-4:]})>"

    @property
    def memo_dir(self) -> Path:
        """
        Directory where this user's puzzle inputs, answers etc. are stored on filesystem.
        """
        return AOCD_DATA_DIR / self.id

    def get_stats(
        self, years: int | t.Iterable[int] | None = None
    ) -> dict[str, dict[PuzzlePart, PuzzleStats]]:
        """
        Parsed version of your personal stats (rank, solve time, score).
        See https://adventofcode.com/<year>/leaderboard/self when logged in.
        """
        aoc_now = datetime.now(tz=AOC_TZ)
        all_years = range(2015, aoc_now.year + int(aoc_now.month == 12))
        if isinstance(years, int):
            years = (years,)
        if years is None:
            years = all_years
        invalid_years = sorted([y for y in years if y not in all_years])
        if invalid_years:
            bad = ', '.join(map(str, invalid_years))
            raise ValueError(f"Invalid years: {bad}")
        days = {str(i) for i in range(1, 26)}
        results = {}
        ur_broke = "You haven't collected any stars"
        for year in years:
            url = f"https://adventofcode.com/{year}/leaderboard/self"
            response = http.get(url, token=self.token, redirect=False)
            if 300 <= response.status < 400:
                # expired tokens 302 redirect to the overall leaderboard
                msg = f"the auth token ...{self.token[-4:]} is dead"
                raise DeadTokenError(msg)
            if response.status >= 400:
                raise AocdError(f"HTTP {response.status} at {url}")
            soup = _get_soup(response.data)
            if soup.article is None and ur_broke in soup.main.text:
                continue
            stats_txt = soup.article.pre.text
            lines = stats_txt.splitlines()
            lines = [x for x in lines if x.split()[0] in days]
            for line in reversed(lines):
                vals = line.split()
                day = int(vals[0])
                k = f"{year}/{day:02d}"
                results[k] = {}
                results[k]["a"] = {
                    "time": _parse_duration(vals[1]),
                    "rank": int(vals[2]),
                    "score": int(vals[3]),
                }
                if vals[4] != "-":
                    results[k]["b"] = {
                        "time": _parse_duration(vals[4]),
                        "rank": int(vals[5]),
                        "score": int(vals[6]),
                    }
        return results


def default_user() -> User:
    """
    Discover user's token from the environment or file, and exit with a diagnostic
    message if none can be found. This default user is used whenever a token or user id
    was otherwise unspecified.
    """
    # export your session id as AOC_SESSION env var
    cookie = os.getenv("AOC_SESSION")
    if cookie:
        return User(token=cookie)

    # or chuck it in a plaintext file at ~/.config/aocd/token
    try:
        cookie = (AOCD_CONFIG_DIR / "token").read_text(encoding="utf-8").split()[0]
    except FileNotFoundError:
        pass
    if cookie:
        return User(token=cookie)

    msg = dedent(
        f"""\
        ERROR: AoC session ID is needed to get your puzzle data!
        You can find it in your browser cookies after login.
            1) Save the cookie into a text file {AOCD_CONFIG_DIR / "token"}, or
            2) Export the cookie in environment variable AOC_SESSION

        See https://github.com/wimglenn/advent-of-code-wim/issues/1 for more info.
        """
    )
    print(colored(msg, color="red"), file=sys.stderr)
    raise AocdError("Missing session ID")


class Puzzle:

    def __init__(self, year: int, day: int, user: (User | None)=None) -> None:
        self.year = year
        self.day = day
        self._user = user or default_user()
        self._input_data = None
        self._examples = None
        self._title = None
        self._prose = None
        self._submit_results = None
        self._answers = {}
        self._easter_eggs = None

    @property
    def user(self) -> User:
        return self._user

    @property
    def input_data(self) -> str:
        if self._input_data is None:
            path = self.user.memo_dir / f"{self.year}_{self.day:02d}_input.txt"
            try:
                self._input_data = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                url = f"https://adventofcode.com/{self.year}/day/{self.day}/input"
                response = http.get(url, token=self.user.token)
                if response.status >= 400:
                    raise AocdError(f"HTTP {response.status} at {url}")
                self._input_data = response.data.decode("utf-8")
                _ensure_intermediate_dirs(path)
                path.write_text(self._input_data, encoding="utf-8")
        return self._input_data

    @property
    def examples(self) -> list[Example]:
        if self._examples is None:
            self._examples = self._get_examples()
        return self._examples

    def _get_examples(self, parser_name='reference'):
        try:
            parser = _load_example_parser(name=parser_name)
            return parser(self._get_prose())
        except ExampleParserError:
            return []

    @cached_property
    def title(self) -> str:
        soup = self._request_puzzle_page()
        title = soup.article.h2.text
        return title.replace("-", "").strip()

    def _repr_pretty_(self, p, cycle):
        if cycle:
            p.text("Puzzle(...)")
        else:
            p.text(f"<Puzzle {self.year}/{self.day:02d}: {self.title!r}>")

    def _coerce_val(self, val):
        if isinstance(val, (int, float, Decimal, Fraction)):
            return str(val)
        if isinstance(val, str):
            return val.strip()
        raise TypeError(f"Can't coerce {type(val)} to answer")

    @property
    def answer_a(self) -> str:
        return self._get_answer("a")

    @answer_a.setter
    def answer_a(self, val: AnswerValue) -> None:
        self._submit(self._coerce_val(val), "a")

    @property
    def answered_a(self) -> bool:
        return self.answered("a")

    @property
    def answer_b(self) -> str:
        return self._get_answer("b")

    @answer_b.setter
    def answer_b(self, val: AnswerValue) -> None:
        self._submit(self._coerce_val(val), "b")

    @property
    def answered_b(self) -> bool:
        return self.answered("b")

    def answered(self, part: PuzzlePart) -> bool:
        try:
            self._get_answer(part)
            return True
        except PuzzleUnsolvedError:
            return False

    @property
    def answers(self) -> tuple[str, str]:
        a = self._get_answer("a")
        b = self._get_answer("b")
        return (a, b)

    @answers.setter
    def answers(self, val: tuple[AnswerValue, AnswerValue]) -> None:
        a, b = val
        self.answer_a = a
        self.answer_b = b

    @property
    def submit_results(self) -> list[Submission]:
        if self._submit_results is None:
            path = self.user.memo_dir / f"{self.year}_{self.day:02d}_submissions.json"
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self._submit_results = [Submission(**x) for x in data]
            except (FileNotFoundError, json.JSONDecodeError):
                self._submit_results = []
        return self._submit_results

    def _submit(self, value, part, reopen=True, quiet=False):
        if not self._check_already_solved(value, part):
            return

        url = f"https://adventofcode.com/{self.year}/day/{self.day}/answer"
        data = {"level": part, "answer": value}
        response = http.post(url, data=data, token=self.user.token)
        soup = _get_soup(response.data)
        message = soup.article.text

        now = datetime.now(tz=AOC_TZ)
        self._save_submit_result(value, part, message, now)

        if "That's the right answer" in message:
            self._save_correct_answer(value, part)
            if reopen and part == "a":
                self._prose = None  # force refresh to get part b prose
                self._examples = None

        if not quiet:
            print(colored(message, color="green" if "right" in message else "red"))

    def _check_already_solved(self, guess, part):
        if self.answered(part):
            correct = self._get_answer(part)
            if guess == correct:
                print(colored("Already solved!", color="green"))
                return False
            print(colored(f"Already solved! Correct answer is {correct}", color="red"))
            return False

        for sub in reversed(self.submit_results):
            if sub.part == part and sub.answer == guess:
                print(colored(f"Already tried {guess}: {sub.message}", color="yellow"))
                return False

        return True

    def _save_correct_answer(self, value, part):
        self._answers[part] = value
        path = self.user.memo_dir / f"{self.year}_{self.day:02d}_answers.json"
        _ensure_intermediate_dirs(path)
        with atomic_write_file(path) as f:
            json.dump(self._answers, f, indent=2)

    def _save_submit_result(self, value, part, message, when):
        sub = Submission(
            part=part,
            answer=value,
            message=message,
            when=when,
        )
        self.submit_results.append(sub)
        path = self.user.memo_dir / f"{self.year}_{self.day:02d}_submissions.json"
        _ensure_intermediate_dirs(path)
        with atomic_write_file(path) as f:
            data = [s._asdict() for s in self.submit_results]
            json.dump(data, f, indent=2)

    def _get_answer(self, part):
        if part in self._answers:
            return self._answers[part]

        path = self.user.memo_dir / f"{self.year}_{self.day:02d}_answers.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self._answers.update(data)
            return self._answers[part]
        except (FileNotFoundError, json.JSONDecodeError, KeyError):
            raise PuzzleUnsolvedError(f"Part {part} not solved yet")

    def solve(self) -> tuple[AnswerValue, AnswerValue]:
        plugins = get_plugins()
        if len(plugins) != 1:
            raise AocdError(f"Expected exactly 1 plugin, found {len(plugins)}")
        return plugins[0](self.input_data)

    def solve_for(self, plugin: str) -> tuple[AnswerValue, AnswerValue]:
        plugins = {ep.name: ep for ep in get_plugins()}
        if plugin not in plugins:
            raise AocdError(f"Plugin {plugin!r} not found")
        return plugins[plugin](self.input_data)

    @property
    def url(self) -> str:
        return URL.format(year=self.year, day=self.day)

    def view(self) -> None:
        webbrowser.open_new_tab(self.url)

    @property
    def my_stats(self) -> dict[PuzzlePart, PuzzleStats]:
        stats = self.user.get_stats(self.year)
        key = f"{self.year}/{self.day:02d}"
        if key not in stats:
            raise PuzzleUnsolvedError("Puzzle not solved yet")
        return stats[key]

    def _request_puzzle_page(self):
        response = http.get(self.url, token=self.user.token)
        if response.status >= 400:
            raise AocdError(f"HTTP {response.status} at {self.url}")
        return _get_soup(response.data)

    def _get_prose(self):
        if self._prose is None:
            soup = self._request_puzzle_page()
            self._prose = str(soup.article)
        return self._prose

    @property
    def easter_eggs(self) -> list[str]:
        if self._easter_eggs is None:
            soup = self._request_puzzle_page()
            eggs = []
            for img in soup.find_all("img"):
                if "easter" in img.get("src", ""):
                    eggs.append(img["alt"])
            self._easter_eggs = eggs
        return self._easter_eggs

    def unlock_time(self, local: bool = True) -> datetime:
        unlock = datetime(self.year, 12, self.day, 5, 0, 0, tzinfo=AOC_TZ)
        return unlock.astimezone() if local else unlock

    @staticmethod
    def all(user: (User | None) = None) -> t.Iterator[Puzzle]:
        aoc_now = datetime.now(tz=AOC_TZ)
        max_year = aoc_now.year
        if aoc_now.month == 12:
            max_day = min(aoc_now.day, 25)
            yield from (Puzzle(max_year, day, user) for day in range(1, max_day + 1))
        for year in range(2015, max_year):
            yield from (Puzzle(year, day, user) for day in range(1, 26))


def _parse_duration(s):
    """Parse a string like 01:11:16 (hours, minutes, seconds) into a timedelta"""
    if s == ">24h":
        return timedelta(hours=24)
    h, m, s = [int(x) for x in s.split(":")]
    return timedelta(hours=h, minutes=m, seconds=s)


def _load_users():
    # loads the mapping between user ids and tokens. one user can have many tokens,
    # so we can't key the caches off of the token itself.
    path = AOCD_CONFIG_DIR / "tokens.json"
    try:
        users = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        users = {"default": default_user().token}
    return users


@cache
def _load_example_parser(group="adventofcode.examples", name="reference"):
    # lazy-loads a plugin used to parse sample data, and cache it
    try:
        # Python 3.10+ - group/name selectable entry points
        eps = entry_points().select(group=group, name=name)
    except AttributeError:
        # Python 3.9 - dict interface
        eps = [ep for ep in entry_points()[group] if ep.name == name]
    if not eps:
        msg = f"could not find the example parser plugin {group=}/{name=}"
        raise ExampleParserError(msg)
    if len(eps) > 1:
        log.warning("expected unique entrypoint but found %d entrypoints", len(eps))
    ep = next(iter(eps))
    parser = ep.load()
    log.debug("loaded example parser %r", parser)
    return parser
