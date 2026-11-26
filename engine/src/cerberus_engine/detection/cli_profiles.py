"""Load explicit parser plugins for the detection commands."""

import argparse
import sys
from pathlib import Path

from .models import ParserProfile
from .profiles import ProfileVersion


def _profile_component(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("Profile keys and versions must be nonempty.")
    return value


def add_profile_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--plugin", type=Path, action="append", default=[], help="Load a local parser plugin file")
    parser.add_argument("--plugin-dir", type=Path, action="append", default=[], help="Load local parser plugins from a directory")
    parser.add_argument(
        "--available-profile", action="append", nargs=2, metavar=("KEY", "VERSION"),
        type=_profile_component, default=[], help="Restrict detection to a loaded profile key and version (repeatable)",
    )


def load_cli_profiles(args: argparse.Namespace) -> tuple[tuple[ParserProfile, ...], frozenset[ProfileVersion]]:
    if not args.plugin and not args.plugin_dir:
        if args.available_profile:
            print("Load plugins with --plugin or --plugin-dir to make profiles available for detection.", file=sys.stderr)
        return (), frozenset()

    try:
        from cerberus_engine.parsing.errors import ParserError
        from cerberus_engine.parsing.handoff import available_profiles
        from cerberus_engine.plugin_runtime import PluginRegistry
        from cerberus_engine.plugin_runtime.detection import parser_profiles
    except ModuleNotFoundError as error:
        raise ValueError("Loading parser plugins requires the common parser runtime and its dependencies.") from error

    try:
        registry = PluginRegistry()
        for directory in args.plugin_dir:
            registry.load_directory(directory)
        for path in args.plugin:
            registry.load_path(path)
        available = available_profiles(registry)
        if args.available_profile:
            available = available.intersection(tuple(pair) for pair in args.available_profile)
        profiles = tuple(profile for profile in parser_profiles(registry, available)
                         if (profile.key, profile.version) in available)
    except ParserError as error:
        raise ValueError(f"{error.diagnostic.code} {error}") from error

    return profiles, frozenset((profile.key, profile.version) for profile in profiles)
