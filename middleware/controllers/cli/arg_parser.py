"""
Argument parsing module for the Image-Toolkit framework.

This module provides a unified interface for parsing command-line arguments
across all entry points of the application.
"""

import argparse
import sys
from typing import Sequence

from middleware.src._version import __version__
from middleware.src.constants import APP_STYLES, SUPPORTED_IMG_FORMATS


class ConfigsParser(argparse.ArgumentParser):
    """
    Custom ArgumentParser to handle string-based nargs correctly.
    """

    def _str_to_nargs(self, nargs):
        if isinstance(nargs, Sequence) and len(nargs) == 1:
            return nargs[0].split() if isinstance(nargs[0], str) else nargs
        else:
            return nargs

    def parse_process_args(self, args=None):
        if args is None:
            args = sys.argv[1:]

        actions_to_check = list(self._actions)

        # Handle subparser actions
        command_name = None
        if args and not args[0].startswith("-"):
            command_name = args[0]

        if command_name:
            subparsers_action = next(
                (
                    a
                    for a in actions_to_check
                    if isinstance(a, argparse._SubParsersAction)
                ),
                None,
            )
            if subparsers_action and command_name in subparsers_action.choices:
                sub_parser = subparsers_action.choices[command_name]
                actions_to_check.extend(sub_parser._actions)

                # Check for secondary subcommands (e.g., 'core convert')
                if len(args) > 1 and not args[1].startswith("-"):
                    sub_command_name = args[1]
                    inner_subparsers_action = next(
                        (
                            a
                            for a in sub_parser._actions
                            if isinstance(a, argparse._SubParsersAction)
                        ),
                        None,
                    )
                    if (
                        inner_subparsers_action
                        and sub_command_name in inner_subparsers_action.choices
                    ):
                        actions_to_check.extend(
                            inner_subparsers_action.choices[sub_command_name]._actions
                        )

        # Process nargs string-to-list conversion
        for action in actions_to_check:
            if action.dest == "help":
                continue
            if action.nargs is not None and action.type is not None:
                opts = action.option_strings
                idx = next((i for i, x in enumerate(args) if x in opts), None)
                if idx is not None and (idx + 1) < len(args):
                    arg_val = args[idx + 1]
                    if isinstance(arg_val, str) and not arg_val.startswith("-"):
                        arg_parts = arg_val.split()
                        if len(arg_parts) > 1:
                            args[idx + 1 : idx + 2] = arg_parts

        subnamespace = super().parse_args(args)
        parsed_args_dict = vars(subnamespace)
        filtered_args = {
            key: value if value != "" else None
            for key, value in parsed_args_dict.items()
        }

        command = filtered_args.pop("command", None)
        return command, filtered_args

    def error_message(self, message, print_help=True):
        print(message)
        if print_help:
            self.print_help()
        sys.exit(1)


class _LowercaseAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if values is not None:
            values = str(values).lower()
        setattr(namespace, self.dest, values)


class _StoreDictKeyPair(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        my_dict = {}
        for kv in values:
            if "=" in kv:
                k, v = kv.split("=", 1)
                my_dict[k] = v
            else:
                raise argparse.ArgumentError(
                    self, f"Could not parse '{kv}' as key=value"
                )
        setattr(namespace, self.dest, my_dict)


# --- Argument Builder Functions ---


def add_convert_flags(parser):
    """Flags shared by `core convert` and the documented top-level `convert`."""
    parser.add_argument(
        "-i",
        "--input",
        "--input_path",
        dest="input",
        nargs="+",
        required=True,
        help="Input file(s) or directory",
    )
    parser.add_argument(
        "-o",
        "--output",
        "--output_path",
        dest="output",
        help="Output directory or file",
    )
    parser.add_argument(
        "-f",
        "--format",
        "--output_format",
        dest="format",
        default="png",
        choices=SUPPORTED_IMG_FORMATS,
        help="Target format",
    )
    parser.add_argument(
        "--input_formats",
        nargs="+",
        default=None,
        help="When the input is a directory, only convert these extensions",
    )
    parser.add_argument(
        "-q", "--quality", type=int, default=95, help="JPEG/WebP quality (0-100)"
    )
    parser.add_argument("-r", "--recursive", action="store_true", help="Recursive search")
    return parser


def add_core_args(parser):
    core_subparsers = parser.add_subparsers(dest="core_command", required=True)

    add_convert_flags(core_subparsers.add_parser("convert", help="Convert image formats"))

    # Merge
    merge = core_subparsers.add_parser("merge", help="Merge multiple images")
    merge.add_argument("-i", "--input", nargs="+", required=True, help="Input images")
    merge.add_argument("-o", "--output", required=True, help="Output path")
    merge.add_argument(
        "-d",
        "--direction",
        default="horizontal",
        choices=["horizontal", "vertical", "grid"],
        help="Merge direction",
    )
    merge.add_argument(
        "-s", "--spacing", type=int, default=0, help="Spacing between images"
    )
    merge.add_argument(
        "--grid_size", nargs=2, type=int, help="Grid dimensions (rows cols)"
    )

    # Stitch
    stitch = core_subparsers.add_parser("stitch", help="Stitch images into a panorama")
    stitch.add_argument(
        "-i", "--input", nargs="+", required=True, help="Input images or directory"
    )
    stitch.add_argument("-o", "--output", help="Output path")

    return parser


def add_web_args(parser):
    web_subparsers = parser.add_subparsers(dest="web_command", required=True)

    crawl = web_subparsers.add_parser("crawl", help="Crawl images from web")
    crawl.add_argument("-q", "--query", required=True, help="Search query or URL")
    crawl.add_argument(
        "-l", "--limit", type=int, default=10, help="Max images to download"
    )
    crawl.add_argument("-o", "--output", default="./downloads", help="Output directory")

    return parser


def add_database_args(parser):
    db_subparsers = parser.add_subparsers(dest="db_command", required=True)

    search = db_subparsers.add_parser("search", help="Search in image database")
    search.add_argument("-q", "--query", required=True, help="Search query")
    search.add_argument(
        "-n", "--limit", dest="limit", type=int, default=50, help="Max results"
    )

    return parser


def add_migrations_args(parser):
    mig_subparsers = parser.add_subparsers(dest="migrations_command", required=True)

    def _add_credentials(sub):
        sub.add_argument("--account-name", dest="account_name", required=True,
                          help="Vault account name used as the SQLCipher salt.")
        sub.add_argument("--password", help="Vault password. Prompted securely when omitted.")
        sub.add_argument("--db-path", dest="db_path", default=None)

    mig_subparsers.add_parser("backup", help="Create the pre-migration backup (step 000)")

    create_db = mig_subparsers.add_parser("create-db", help="Create/upgrade library.db (step 001)")
    _add_credentials(create_db)

    migrate_listings = mig_subparsers.add_parser(
        "migrate-listings", help="Migrate legacy listings_secure.db (step 002)"
    )
    _add_credentials(migrate_listings)
    migrate_listings.add_argument("--legacy-db-path", dest="legacy_db_path", default=None)

    migrate_pgvector = mig_subparsers.add_parser(
        "migrate-pgvector", help="Migrate the legacy pgvector image index (step 003)"
    )
    _add_credentials(migrate_pgvector)

    verify = mig_subparsers.add_parser("verify", help="Verify the migration (step 004)")
    _add_credentials(verify)
    verify.add_argument("--legacy-db-path", dest="legacy_db_path", default=None)

    run_all = mig_subparsers.add_parser("run-all", help="Run steps 000→004")
    _add_credentials(run_all)
    run_all.add_argument("--legacy-db-path", dest="legacy_db_path", default=None)
    run_all.add_argument("--skip-postgres", action="store_true")
    run_all.add_argument("--force", action="store_true")

    clean_benchmark = mig_subparsers.add_parser(
        "clean-benchmark-data",
        help="Remove orphaned benchmark rows/groups left in library.db",
    )
    _add_credentials(clean_benchmark)
    clean_benchmark.add_argument("--dry-run", action="store_true")

    upgrade_tags = mig_subparsers.add_parser(
        "upgrade-tag-categories",
        help="Migrate tags.type to the tag_categories/category_id model",
    )
    _add_credentials(upgrade_tags)

    return parser


def add_model_args(parser):
    model_subparsers = parser.add_subparsers(dest="model_command", required=True)

    gen = model_subparsers.add_parser(
        "generate", help="Generate images using ML models"
    )
    gen.add_argument("-p", "--prompt", required=True, help="Generation prompt")
    gen.add_argument("-o", "--output", required=True, help="Output path")
    gen.add_argument("--model", default="stable-diffusion", help="Model name")

    return parser


def add_stitch_args(parser):
    """Top-level `stitch` command: single-sequence or batch-directory mode."""
    # Single-sequence mode
    parser.add_argument(
        "-i",
        "--input",
        nargs="+",
        metavar="PATH",
        help="Input image files or a single directory of frames",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="PATH",
        default="",
        help="Output file path (single-sequence mode)",
    )
    # Batch mode
    parser.add_argument(
        "--batch-dir",
        metavar="DIR",
        default="",
        help=(
            "Batch mode: stitch each sub-directory of DIR as an independent sequence. "
            "Mutually exclusive with -i/-o."
        ),
    )
    parser.add_argument(
        "--output-suffix",
        metavar="SUFFIX",
        default="_stitched",
        help="Suffix appended to each sub-directory name to form the output filename "
             "(default: '_stitched').  Example: 'ep01' → 'ep01_stitched.png'.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help=(
            "Skip sequences whose output file already exists. "
            "Progress is also tracked in <batch-dir>/.stitch_progress.json."
        ),
    )
    parser.add_argument(
        "--renderer",
        default="seam",
        choices=["seam", "median", "first", "blend"],
        help="Render mode passed to AnimeStitchPipeline (default: seam)",
    )
    return parser


def add_gui_args(parser):
    parser.add_argument(
        "--app_style",
        action=_LowercaseAction,
        default="fusion",
        choices=APP_STYLES,
        help="GUI Style",
    )
    parser.add_argument(
        "--no_dropdown", action="store_true", help="Disable dropdown menu"
    )
    parser.add_argument(
        "--enable-manager", action="store_true", help="Enable internal manager features"
    )
    return parser


def get_main_parser():
    parser = ConfigsParser(
        description="Image-Toolkit CLI", formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument(
        "-v", "--version", action="version", version=f"Image Toolkit {__version__}"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    add_core_args(subparsers.add_parser("core", help="Core image operations"))
    # README / AGENTS.md: `python middleware/main.py convert --output_format png --input_path ...`
    add_convert_flags(subparsers.add_parser("convert", help="Convert image formats"))
    add_web_args(subparsers.add_parser("web", help="Web-based operations"))
    add_database_args(subparsers.add_parser("database", help="Database operations"))
    add_migrations_args(subparsers.add_parser("migrations", help="Library DB migration operations"))
    add_model_args(subparsers.add_parser("model", help="ML model operations"))
    add_gui_args(subparsers.add_parser("gui", help="Launch GUI"))
    add_stitch_args(subparsers.add_parser(
        "stitch",
        help="Stitch frames into a panorama (single or batch mode). \n"
             "Example: python middleware/main.py stitch --batch-dir ./sequences/ --resume",
    ))
    subparsers.add_parser("slideshow", help="Start slideshow daemon")

    # update-settings subcommand
    update_settings = subparsers.add_parser(
        "update-settings",
        help="Bulk update settings fields/paths using a template/pattern without GUI"
    )
    update_settings.add_argument(
        "--search",
        required=True,
        help="The substring or pattern to search for (e.g., 'data')"
    )
    update_settings.add_argument(
        "--replace",
        required=True,
        help="The replacement string (e.g., 'Data')"
    )
    update_settings.add_argument(
        "--regex",
        action="store_true",
        help="Interpret search as a regular expression"
    )
    update_settings.add_argument(
        "--password",
        help="Master password for secure vault. If omitted, you will be prompted."
    )
    update_settings.add_argument(
        "--account",
        default="a",
        help="Vault account name (default: 'a')"
    )

    return parser


def validate_core_args(opts):
    if opts.get("core_command") == "merge" and opts.get("direction") == "grid" and not opts.get("grid_size"):
        raise argparse.ArgumentError(
            None, "Merge mode 'grid' requires --grid_size R C"
        )
    return opts


def parse_params():
    parser = get_main_parser()
    try:
        command, opts = parser.parse_process_args()

        # `convert` is a documented alias of `core convert`.
        if command == "convert":
            opts["core_command"] = opts.get("core_command") or "convert"
            command = "core"

        # Simple validation
        if command == "core":
            opts = validate_core_args(opts)

        return command, opts
    except Exception as e:
        parser.error_message(f"Error: {e}")
