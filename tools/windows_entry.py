"""Portable launcher. Double-click for the demo or pass regular CLI arguments."""
import sys

from omni_vision.__main__ import main

if __name__ == "__main__":
    if len(sys.argv) == 1:
        sys.argv.append("demo")
    main()
