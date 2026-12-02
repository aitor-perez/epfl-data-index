"""The `edi-pipeline` command: one subcommand per step (edi_pipeline.steps).

    edi-pipeline download  [--since YEAR] [--refresh]
    edi-pipeline match     [--since YEAR] [--data DIR] [--refresh]
    edi-pipeline resolve   [--since YEAR] [--data DIR] [--refresh] [--no-judge]
                           [--batches N] [--batch-size N] [--workers N]
    edi-pipeline works     [--since YEAR] [--data DIR] [--refresh]
    edi-pipeline documents [--since YEAR] [--data DIR]
    edi-pipeline index     [--data DIR] [--name INDEX]
    edi-pipeline run       resolve, works, documents; with --index [NAME], index too

Also `python -m edi_pipeline.cli`.
"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

from edi_pipeline.env import load_env


def _parser() -> argparse.ArgumentParser:
    since = argparse.ArgumentParser(add_help=False)
    since.add_argument("--since", type=int, default=None, metavar="YEAR",
                       help="first Infoscience year (OpenAlex starts one year earlier); "
                            "default: the pipeline's window, 10 calendar years before the current one")
    data = argparse.ArgumentParser(add_help=False)
    data.add_argument("--data", type=Path, default=Path("data"), metavar="DIR",
                      help="folder of the steps' results (default: data)")
    refresh = argparse.ArgumentParser(add_help=False)
    refresh.add_argument("--refresh", action="store_true",
                         help="download every year again, ignoring the yearly cache")
    judge = argparse.ArgumentParser(add_help=False)
    judge.add_argument("--no-judge", action="store_true", help="plain run: the LLM judge is not asked")
    judge.add_argument("--batches", type=int, default=None, metavar="N",
                       help="how many times the judge is asked (default: 40, config.JUDGE_BATCHES)")
    judge.add_argument("--batch-size", type=int, default=None, metavar="N",
                       help="questions per batch (default: 125, config.JUDGE_BATCH_SIZE)")
    judge.add_argument("--workers", type=int, default=8, metavar="N",
                       help="processes used by setmatch (default 8)")

    parser = argparse.ArgumentParser(prog="edi-pipeline", description="EPFL Data Index pipeline, step by step.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="STEP")
    commands.add_parser("download", parents=[since, refresh], help="both sources into the yearly cache")
    commands.add_parser("match", parents=[since, data, refresh],
                        help="match Infoscience and OpenAlex publications")
    commands.add_parser("resolve", parents=[since, data, refresh, judge],
                        help="disambiguate the authors, keep the researchers' clusters")
    commands.add_parser("works", parents=[since, data, refresh],
                        help="fetch the kept researchers' works, say who signed what")
    commands.add_parser("documents", parents=[since, data], help="build the index documents")
    index = commands.add_parser("index", parents=[data],
                                help="replace the index's publications, professors and units by the documents")
    index.add_argument("--name", default=None, metavar="INDEX", help="index to write to (default: the default index)")
    run = commands.add_parser("run", parents=[since, data, refresh, judge],
                              help="resolve, works and documents in a row")
    run.add_argument("--index", metavar="NAME", nargs="?", const="", default=None,
                     help="index the documents at the end (default index when no name is given)")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    load_env()  # before the rest of edi_pipeline: its config reads env vars at import time
    from edi_pipeline import steps

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)   # one line per judge request otherwise
    logging.getLogger("setmatch.model.partition").setLevel(logging.WARNING)  # one line per name

    def judge_options() -> dict:
        return {"judge": not args.no_judge, "batches": args.batches,
                "batch_size": args.batch_size, "workers": args.workers}

    if args.command == "download":
        steps.download(args.since, args.refresh)
    elif args.command == "match":
        steps.match(args.since, args.data, args.refresh)
    elif args.command == "resolve":
        steps.resolve(args.since, args.data, args.refresh, **judge_options())
    elif args.command == "works":
        steps.works(args.since, args.data, args.refresh)
    elif args.command == "documents":
        steps.documents(args.since, args.data)
    elif args.command == "index":
        steps.index(args.data, args.name)
    elif args.command == "run":
        steps.run(args.since, args.data, args.refresh, to_index=args.index is not None,
                  index_name=args.index or None, **judge_options())


if __name__ == "__main__":
    main()
