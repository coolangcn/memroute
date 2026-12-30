#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""memroute standalone launcher (works directly from a git checkout with `python -B -S`)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from memroute.cli import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
