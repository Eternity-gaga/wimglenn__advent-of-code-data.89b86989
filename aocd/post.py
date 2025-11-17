from __future__ import annotations

import logging
import typing as t

from .get import current_day
from .get import most_recent_year
from .models import default_user
from .models import Puzzle
from .models import User
from .types import AnswerValue
from .types import PuzzlePart

if t.TYPE_CHECKING:
    from urllib3 import BaseHTTPResponse


log: logging.Logger = logging.getLogger(__name__)


def submit(answer: AnswerValue, part: (PuzzlePart | None)=None, day: (int |
    None)=None, year: (int | None)=None, session: (str | None)=None, reopen:
    bool=True, quiet: bool=False) ->(BaseHTTPResponse | None):
    """
    Submit your answer to adventofcode.com, and print the response to the terminal.
    The only required argument is `answer`, all others can usually be introspected
    from the caller of submit, and whether part b has already been unlocked.
    `answer` can be a string or a number (numbers will be coerced into strings).

    Results are only submitted to the server if the puzzle has not been solved already.
    Additionally, aocd has some internal checks to prevent submitting the same answer
    twice, and to prevent submitting answers which are certain to be incorrect.

    The result of the submission is printed to the terminal. Pass `quiet=True` to
    suppress the printout.

    If it was necessary to POST to adventofcode.com, the HTTP response from the server
    is returned as a `urllib3.HTTPResponse` instance, otherwise the return is None.

    When `reopen` is True (the default), and the puzzle was just solved correctly, this
    function will automatically open/refresh the puzzle page in a new browser tab so
    that you can read the next part quickly. Pass `reopen=False` to suppress this
    feature.
    """
    user = default_user() if session is None else User(token=session)
    if year is None:
        year = most_recent_year()
    if day is None:
        day = current_day()
    puzzle = Puzzle(year=year, day=day, user=user)
    
    if part is None:
        part = puzzle.which_part_b()
    
    answer_str = str(answer)
    
    # Check if answer was already submitted before
    if answer_str in puzzle.answers[part]:
        if not quiet:
            log.info(f"Already submitted answer {answer_str!r} for part {part}")
        return None
    
    # Check if puzzle is already solved
    if puzzle.answers[part] and puzzle.answers[part][-1].correct:
        if not quiet:
            log.info(f"Part {part} already solved with correct answer")
        return None
    
    # Submit the answer
    response = puzzle._submit(answer_str, part, reopen=reopen)
    
    if not quiet:
        if response is not None:
            if "That's the right answer" in response.text:
                log.info(f"Correct answer for part {part}: {answer_str}")
            elif "That's not the right answer" in response.text:
                log.warning(f"Wrong answer for part {part}: {answer_str}")
            elif "You gave an answer too recently" in response.text:
                log.warning("Submitted too quickly - please wait before submitting again")
            else:
                log.info(f"Submission response: {response.text.strip()}")
    
    return response
