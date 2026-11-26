import argparse
import os
from pathlib import Path

from .engine import Engine
from .mcp import serve
from .portal import Portal


def main():
    parser = argparse.ArgumentParser(description='OpenHIS本机模拟医院MCP适配层（stdio）')
    parser.add_argument('--runtime', type=Path, default=Path.home() / 'Library/Application Support/OpenHIS-Agent')
    args = parser.parse_args()
    os.umask(0o077)
    engine = Engine(args.runtime)
    portal = Portal(engine)
    try:
        serve(engine)
    finally:
        portal.close()
        engine.close()


if __name__ == '__main__':
    main()
