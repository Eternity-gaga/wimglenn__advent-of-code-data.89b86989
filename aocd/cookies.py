import argparse
import glob
import json
import logging
import os
import sys

from .exceptions import DeadTokenError
from .models import AOCD_CONFIG_DIR
from .utils import _ensure_intermediate_dirs
from .utils import colored
from .utils import get_owner


log: logging.Logger = logging.getLogger(__name__)


def get_working_tokens() -> dict[str, str]:
    """Check browser cookie storage for session tokens from .adventofcode.com domain."""
    log.debug("checking for installation of browser-cookie3 package")
    try:
        import browser_cookie3 as bc3  # soft dependency
    except ImportError:
        sys.exit("To use this feature you must pip install browser-cookie3")

    log.info("checking browser storage for tokens, this might pop up an auth dialog!")
    log.info("checking chrome cookie jar...")
    cookie_files = glob.glob(os.path.expanduser("~/.config/google-chrome/*/Cookies"))
    cookie_files.append(None)
    chrome_cookies = []
    for cf in cookie_files:
        try:
            chrome = bc3.chrome(cookie_file=cf, domain_name=".adventofcode.com")
        except Exception as err:
            log.debug("Couldn't scrape chrome - %s: %s", type(err), err)
        else:
            chrome_cookies += [c for c in chrome if c.name == "session"]
    log.info("%d candidates from chrome", len(chrome_cookies))
    chrome = chrome_cookies

    log.info("checking firefox cookie jar...")
    try:
        firefox = bc3.firefox(domain_name=".adventofcode.com")
    except Exception as err:
        log.debug("Couldn't scrape firefox - %s: %s", type(err), err)
        firefox = []
    else:
        firefox = [c for c in firefox if c.name == "session"]
        log.info("%d candidates from firefox", len(firefox))

    log.info("checking edge cookie jar...")
    try:
        edge = bc3.edge(domain_name=".adventofcode.com")
    except Exception as err:
        log.debug("Couldn't scrape edge - %s: %s", type(err), err)
        edge = []
    else:
        edge = [c for c in edge if c.name == "session"]
        log.info("%d candidates from edge", len(edge))

    cookies = chrome + firefox + edge
    # order preserving de-dupe
    tokens = list({}.fromkeys([c.value for c in cookies if c.value is not None]))
    removed = len(cookies) - len(tokens)
    if removed:
        log.info("Removed %d duplicate%s", removed, "s"[: removed - 1])

    result = {}  # map of {token: auth source}
    for token in tokens:
        try:
            owner = get_owner(token)
        except DeadTokenError:
            pass
        else:
            result[token] = owner

    return result


def scrape_session_tokens() ->None:
    """Scrape AoC session tokens from your browser's cookie storage."""
    """TODO: Implement this function"""
    tokens = get_working_tokens()
    if not tokens:
        log.error("No valid session tokens found in browser storage")
        return
    
    config_path = os.path.join(AOCD_CONFIG_DIR, "tokens.json")
    _ensure_intermediate_dirs(config_path)
    
    with open(config_path, "w") as f:
        json.dump(tokens, f, indent=2)
    
    log.info("Saved %d session token%s to %s", 
             len(tokens), 
             "s"[:len(tokens)!=1],
             colored(config_path, "green"))
