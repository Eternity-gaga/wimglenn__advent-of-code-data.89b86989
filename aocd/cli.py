import argparse
import datetime
import logging
from functools import partial
from importlib.metadata import version

from .get import get_data
from .get import most_recent_year
from .models import _load_users
from .models import Puzzle
from .utils import _cli_guess
from .utils import AOC_TZ
from .utils import get_plugins


def main() ->None:
    """Get your puzzle input data, caching it if necessary, and print it on stdout."""
    """TODO: Implement this function"""
    parser = argparse.ArgumentParser(description="Get Advent of Code puzzle input")
    parser.add_argument("day", type=int, help="Day of puzzle")
    parser.add_argument("year", type=int, nargs="?", default=most_recent_year(), 
                        help="Year of puzzle (default: most recent)")
    args = parser.parse_args()
    
    data = get_data(args.day, args.year)
    print(data)
