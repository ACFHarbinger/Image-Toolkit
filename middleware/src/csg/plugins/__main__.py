"""Command line for local plugin management: list, install, enable, disable, unquarantine."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

from middleware.src.csg.plugins.errors import PluginError
from middleware.src.csg.plugins.manifest import CSG_PLUGIN_API_VERSION
from middleware.src.csg.plugins.permissions import ENFORCEMENT, Permissions
from middleware.src.csg.plugins.registry import PluginRegistry


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m middleware.src.csg.plugins", description=__doc__)
    parser.add_argument("--plugins-dir", help="plugin directory (default: $XDG_DATA_HOME/cel-shaded-generator/plugins)")
    parser.add_argument("--state-dir", help="state directory (default: $XDG_STATE_HOME/cel-shaded-generator)")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="show installed plugins, their status and permissions")
    listing.add_argument("--json", action="store_true", help="print the listing as JSON")
    install = commands.add_parser("install", help="copy a plugin directory in (does not enable it)")
    install.add_argument("source")
    install.add_argument("--force", action="store_true", help="allow reinstalling or downgrading")
    for name, text in (
        ("enable", "enable a plugin and approve its declared permissions"),
        ("disable", "disable a plugin"),
        ("unquarantine", "release a quarantined plugin"),
    ):
        commands.add_parser(name, help=text).add_argument("plugin_id")
    return parser


def _print_listing(listing: list[dict[str, Any]]) -> None:
    print(f"plugin API {CSG_PLUGIN_API_VERSION}; permission enforcement is {ENFORCEMENT}")
    if not listing:
        print("no plugins installed")
    for plugin in listing:
        version = plugin.get("version", "?")
        reason = f" ({plugin['reason']})" if plugin.get("reason") else ""
        print(f"{plugin['plugin_id']} {version}  {plugin['status']}{reason}")
        for operation in plugin["operations"]:
            permissions = Permissions.from_manifest(operation["permissions"], operation["name"])
            print(f"  {operation['name']}  {operation['interaction_class']}  permissions: {permissions.summary()}")


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    registry = PluginRegistry(plugins_dir=args.plugins_dir, state_dir=args.state_dir)
    try:
        if args.command == "list":
            listing = registry.describe()
            if args.json:
                print(json.dumps(listing, indent=2))
            else:
                _print_listing(listing)
        elif args.command == "install":
            manifest = registry.install(args.source, force=args.force)
            print(f"installed {manifest.plugin_id} {manifest.plugin_version}; enable it to use it")
        elif args.command == "enable":
            manifest = registry.enable(args.plugin_id)
            print(f"enabled {manifest.plugin_id} {manifest.plugin_version} with these permissions:")
            for spec in manifest.operations.values():
                print(f"  {spec.name}: {spec.permissions.summary()}")
        else:
            getattr(registry, args.command)(args.plugin_id)
            print(f"{args.command}d {args.plugin_id}")
    except PluginError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        registry.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
