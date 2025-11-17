import os
import re

import urllib3


def get_ipynb_path():
    """TODO: Implement this function"""
    current_dir = os.getcwd()
    for file in os.listdir(current_dir):
        if file.endswith('.ipynb'):
            return os.path.join(current_dir, file)
    return None
