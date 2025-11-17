from __future__ import annotations

import argparse
import logging
import os
import platform
import shutil
import sys
import time
import typing as t
from collections import deque
from datetime import datetime
from functools import cache
from importlib.metadata import entry_points
from importlib.metadata import version
from itertools import cycle
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

import bs4
import urllib3

from .exceptions import DeadTokenError

if sys.version_info >= (3, 10):
    # Python 3.10+
    from importlib.metadata import EntryPoints as _EntryPointsType
else:
    # Python 3.9
    from importlib.metadata import EntryPoint

    _EntryPointsType = list[EntryPoint]

log: logging.Logger = logging.getLogger(__name__)
AOC_TZ = ZoneInfo("America/New_York")
_v = version("advent-of-code-data")
USER_AGENT = f"github.com/wimglenn/advent-of-code-data v{_v} by hey@wimglenn.com"


class HttpClient:
    # every request to adventofcode.com goes through this wrapper
    # so that we can put in user agent header, rate-limit, etc.
    # aocd users should not need to use this class directly.

    pool_manager: urllib3.PoolManager
    req_count: dict[t.Literal["GET", "POST"], int]

    def __init__(self) -> None:
        proxy_url = os.environ.get('http_proxy') or os.environ.get('https_proxy')
        if proxy_url:
            self.pool_manager = urllib3.ProxyManager(proxy_url, headers={"User-Agent": USER_AGENT})
        else:
            self.pool_manager = urllib3.PoolManager(headers={"User-Agent": USER_AGENT})
        self.req_count = {"GET": 0, "POST": 0}
        self._max_t = 3.0
        self._cooloff = 0.16
        self._history = deque([time.time() - self._max_t] * 4, maxlen=4)

    def _limiter(self):
        now = time.time()
        t0 = self._history[0]
        if now - t0 < self._max_t:
            # made 4 requests within 3 seconds - you're past the speed limit
            # of 1 req/second and will get a delay of 160ms initially, then
            # increasing exponentially on subsequent occasions. implemented
            # at the AoC author's request:
            #   https://github.com/wimglenn/advent-of-code-data/issues/59
            msg = (
                "you're being rate-limited - slow down on the requests! "
                "see https://github.com/wimglenn/advent-of-code-data/issues/59 "
                "(delay=%.02fs)"
            )
            log.warning(msg, self._cooloff)
            time.sleep(self._cooloff)
            self._cooloff *= 2  # double it for repeat offenders
            self._cooloff = min(self._cooloff, 10)
        self._history.append(now)

    def get(
        self, url: str, token: str | None = None, redirect: bool = True
    ) -> urllib3.BaseHTTPResponse:
        # getting user inputs, puzzle prose, etc
        if token is None:
            headers = self.pool_manager.headers
        else:
            headers = self.pool_manager.headers | {"Cookie": f"session={token}"}
        self._limiter()
        resp = self.pool_manager.request("GET", url, headers=headers, redirect=redirect)
        self.req_count["GET"] += 1
        return resp

    def post(
        self, url: str, token: str, fields: t.Mapping[str, str]
    ) -> urllib3.BaseHTTPResponse:
        # submitting answers
        headers = self.pool_manager.headers | {"Cookie": f"session={token}"}
        self._limiter()
        resp = self.pool_manager.request_encode_body(
            method="POST",
            url=url,
            fields=fields,
            headers=headers,
            encode_multipart=False,
        )
        self.req_count["POST"] += 1
        return resp


http: HttpClient = HttpClient()


def _ensure_intermediate_dirs(path):
    path.expanduser().parent.mkdir(parents=True, exist_ok=True)


def blocker(
    quiet: bool = False,
    dt: float = 0.1,
    datefmt: str | None = None,
    until: tuple[int, int] | None = None,
) -> None:
    """
    This function just blocks until the next puzzle unlocks.
    Pass `quiet=True` to disable the spinner etc.
    Pass `dt` (seconds) to update the status txt more/less frequently.
    Pass until=(year, day) to block until some other unlock date.
    """
    aoc_now = datetime.now(tz=AOC_TZ)
    month = 12
    if until is not None:
        year, day = until
    else:
        year = aoc_now.year
        day = aoc_now.day + 1
        if aoc_now.month < 12:
            day = 1
        elif aoc_now.day >= 25:
            day = 1
            year += 1
    unlock = datetime(year, month, day, tzinfo=AOC_TZ)
    if datetime.now(tz=AOC_TZ) > unlock:
        # it should already be unlocked - nothing to do
        return
    spinner = cycle(r"\|/-")
    localzone = datetime.now().astimezone().tzinfo
    local_unlock = unlock.astimezone(tz=localzone)
    if datefmt is None:
        # %-I does not work on Windows, strip leading zeros manually
        local_unlock = local_unlock.strftime("%I:%M %p").lstrip("0")
    else:
        local_unlock = local_unlock.strftime(datefmt)
    msg = "{} Unlock day %s at %s ({} remaining)" % (unlock.day, local_unlock)
    while datetime.now(tz=AOC_TZ) < unlock:
        remaining = unlock - datetime.now(tz=AOC_TZ)
        remaining = str(remaining).split(".")[0]  # trim microseconds
        if not quiet:
            sys.stdout.write(msg.format(next(spinner), remaining))
            sys.stdout.flush()
        time.sleep(dt)
        if not quiet:
            sys.stdout.write("\r")
    if not quiet:
        # clears the "Unlock day" countdown line from the terminal
        sys.stdout.write("\r".ljust(80) + "\n")
        sys.stdout.flush()


def get_owner(token: str) ->str:
    """
    Find owner of the token.
    Raises `DeadTokenError` if the token is expired/invalid.
    Returns a string like "authtype.username.userid"
    """
    url = "https://adventofcode.com"
    resp = http.get(url, token=token)
    if resp.status != 200:
        raise DeadTokenError("Invalid or expired token")
    
    soup = _get_soup(resp.data.decode("utf-8"))
    user_div = soup.find("div", class_="user")
    if not user_div:
        raise DeadTokenError("No user information found - invalid token")
    
    user_text = user_div.text.strip()
    if not user_text.startswith("(") or not user_text.endswith(")"):
        raise DeadTokenError("Malformed user information")
    
    user_info = user_text[1:-1]  # Remove parentheses
    parts = user_info.split()
    if len(parts) < 3:
        raise DeadTokenError("Unexpected user information format")
    
    authtype = parts[0].lower()
    username = parts[1]
    userid = parts[-1]
    return f"{authtype}.{username}.{userid}"


def atomic_write_file(path: Path, contents_str: str) -> None:
    """
    Atomically write a string to a file by writing it to a temporary file, and then
    renaming it to the final destination name. This solves a race condition where existence
    of a file doesn't necessarily mean the content is valid yet.
    """
    _ensure_intermediate_dirs(path)
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as f:
        log.debug("writing to tempfile @ %s", f.name)
        f.write(contents_str)
    log.debug("moving %s -> %s", f.name, path)
    shutil.move(f.name, path)


def _cli_guess(choice, choices):
    # used by the argument parser so that you can specify user ids with a substring
    # (for example just specifying `-u git` instead of `--users github.wimglenn.119932`
    if choice in choices:
        return choice
    candidates = [c for c in choices if choice in c]
    if len(candidates) > 1:
        msg = f"{choice} ambiguous (could be {', '.join(candidates)})"
        raise argparse.ArgumentTypeError(msg)
    elif not candidates:
        msg = f"invalid choice {choice!r} (choose from {', '.join(choices)})"
        raise argparse.ArgumentTypeError(msg)
    [result] = candidates
    return result


_ANSIColor = t.Literal[
    "black", "red", "green", "yellow", "blue", "magenta", "cyan", "white"
]
_ansi_colors = t.get_args(_ANSIColor)
if platform.system() == "Windows":
    os.system("color")  # hack - makes ANSI colors work in the windows cmd window


def colored(txt: str, color: _ANSIColor | None) -> str:
    if color is None:
        return txt
    code = _ansi_colors.index(color.casefold())
    reset = "\x1b[0m"
    return f"\x1b[{code + 30}m{txt}{reset}"


def get_plugins(group: str = "adventofcode.user") -> _EntryPointsType:
    """
    Currently installed plugins for user solves.
    """
    try:
        # Python 3.10+
        return entry_points(group=group)
    except TypeError:
        # Python 3.9
        return entry_points().get(group, [])


@cache
def _get_soup(html):
    return bs4.BeautifulSoup(html, "html.parser")
