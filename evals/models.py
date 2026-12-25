"""Options shared by the evals, for measuring one model within its free limits."""

import argparse

from groceryassist.config import Settings, get_settings


def add_model_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", help="use only this model, so a backup cannot hide a failure")
    parser.add_argument(
        "--pause", type=float, default=0, help="seconds between questions, for limits per minute"
    )


def settings_for(args: argparse.Namespace) -> Settings:
    settings = get_settings()
    return settings.model_copy(update={"llm_models": [args.model]}) if args.model else settings
