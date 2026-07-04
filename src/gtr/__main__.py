from argparse import ArgumentParser

from .config import CONF


def _parse_args() -> object:
    parser = ArgumentParser()
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    CONF.load_sources(args)


if __name__ == "__main__":
    main()
