from argparse import ArgumentParser

from . import utils as ut


def _parse_args() -> object:
    parser = ArgumentParser()
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    ut.CONF.load_sources(args)


if __name__ == "__main__":
    main()
