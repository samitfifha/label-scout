"""Command-line entry point: ``label-scout --config config.yaml <command>``."""

from __future__ import annotations

import argparse
import logging
import os
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

from label_scout import __version__, booking_scores, export, storage, trello_sync
from label_scout.aggregate import demo_contacts
from label_scout.booking_scores import PROMOTER, VENUE, BookingScore, rank_bookings
from label_scout.bookings import BookingsError, parse_artists, parse_events, reference_keys
from label_scout.collectors import bandcamp, discogs, enrich, tracked
from label_scout.config import Config, ConfigError, load_config
from label_scout.digest import build_digest
from label_scout.followups import followups
from label_scout.history import record_snapshot, whats_new
from label_scout.http_client import NetworkError, PoliteClient
from label_scout.models import LabelScore
from label_scout.ranking import load_groups, rank_groups, rank_labels
from label_scout.tracking import BOOKING_TRACKING, Row, manual_values, parse_tracking

EXIT_OK = 0
EXIT_CONFIG_ERROR = 1
EXIT_NETWORK_ERROR = 2

BANDCAMP_DOMAIN = "bandcamp.com"
DISCOGS_DOMAIN = "api.discogs.com"
DISCOGS_TOKEN_ENV = "DISCOGS_TOKEN"
TRELLO_KEY_ENV = "TRELLO_KEY"
TRELLO_TOKEN_ENV = "TRELLO_TOKEN"
# Order matters: enrich needs the stored Bandcamp items.
SOURCES = ("bandcamp", "discogs", "enrich", "tracked")
DISCOGS_SOURCES = frozenset({"discogs", "enrich", "tracked"})
TOP_SCORE = 20
TOP_STATS = 10
SECONDS_PER_DAY = 24 * 3600
RETRY_BACKOFF_SECONDS = 5.0  # 5+10+20+40 s covers a full 60 s rate-limit window

logger = logging.getLogger(__name__)

Command = Callable[[argparse.Namespace, Config], int]


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser with all sub-commands."""
    parser = argparse.ArgumentParser(
        prog="label-scout",
        description="Find, rank and track record labels that fit an artist's sound.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--config", default="config.yaml", help="path to config.yaml (default: %(default)s)"
    )
    parser.add_argument("--verbose", action="store_true", help="enable DEBUG logging")
    parser.add_argument(
        "--no-cache", action="store_true", help="ignore cached responses (they are refreshed)"
    )
    parser.add_argument(
        "--limit-fans", type=_positive_int, metavar="N", help="only process the first N fans"
    )

    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    collect = commands.add_parser("collect", help="download raw data from a platform")
    collect.add_argument("source", choices=SOURCES, help="platform to collect from")
    collect.set_defaults(handler=_cmd_collect)
    score = commands.add_parser("score", help="aggregate, score and export the CSV (no network)")
    score.set_defaults(handler=_cmd_score)
    run = commands.add_parser("run", help="collect from every platform, then score")
    run.set_defaults(handler=_cmd_run)
    bookings_command = commands.add_parser(
        "bookings", help="rank promoters and clubs from the events (no network)"
    )
    bookings_command.set_defaults(handler=_cmd_bookings)
    digest = commands.add_parser(
        "digest", help="weekly summary: follow-ups, what's new, top (Markdown, no network)"
    )
    digest.add_argument("--output", type=Path, help="write to this file instead of printing")
    digest.set_defaults(handler=_cmd_digest)
    trello = commands.add_parser("trello", help="sync tracked labels and promoters to Trello")
    trello.set_defaults(handler=_cmd_trello)
    stats = commands.add_parser("stats", help="show row counts per table and the top 10")
    stats.set_defaults(handler=_cmd_stats)
    return parser


def build_client(config: Config, *, use_cache: bool, discogs_token: str | None) -> PoliteClient:
    """Create the shared HTTP client from the configuration."""
    contact = f" (+{config.http.contact})" if config.http.contact else ""
    discogs_interval = config.discogs.min_seconds_between_requests
    if not discogs_token:
        discogs_interval = max(discogs_interval, discogs.UNAUTHENTICATED_MIN_INTERVAL)
    return PoliteClient(
        f"LabelScout/{__version__}{contact}",
        min_intervals={
            BANDCAMP_DOMAIN: config.bandcamp.min_seconds_between_requests,
            DISCOGS_DOMAIN: discogs_interval,
        },
        cache_dir=config.paths.cache_dir,
        use_cache=use_cache,
        cache_ttl_seconds=config.http.cache_ttl_days * SECONDS_PER_DAY,
        backoff_base_seconds=RETRY_BACKOFF_SECONDS,
    )


def _cmd_collect(args: argparse.Namespace, config: Config) -> int:
    failures = _collect_sources(args, config, (args.source,))
    return EXIT_NETWORK_ERROR if failures else EXIT_OK


def _cmd_score(_args: argparse.Namespace, config: Config) -> int:
    _score_and_export(config, _rank(config))
    return EXIT_OK


def _cmd_run(args: argparse.Namespace, config: Config) -> int:
    failures = _collect_sources(args, config, SOURCES)
    scores = _rank(config)
    if failures == len(SOURCES) and not scores:
        logger.error("every collector failed and there is no stored data to score")
        return EXIT_NETWORK_ERROR
    _score_and_export(config, scores)
    try:
        _rank_and_export_bookings(config)
    except BookingsError as exc:  # never lose the label data over a bookings file
        logger.error("bookings skipped, data error: %s", exc)
    return EXIT_OK


def _cmd_bookings(_args: argparse.Namespace, config: Config) -> int:
    try:
        _rank_and_export_bookings(config)
    except BookingsError as exc:
        logger.error("bookings data error: %s", exc)
        return EXIT_CONFIG_ERROR
    return EXIT_OK


def _cmd_digest(args: argparse.Namespace, config: Config) -> int:
    today = date.today()
    try:
        ranking, tracking, _events_count = _booking_ranking(config, today)
    except BookingsError as exc:
        logger.error("bookings data error: %s", exc)
        return EXIT_CONFIG_ERROR
    with closing(storage.connect(config.paths.database)) as connection:
        groups = load_groups(connection, config)
        news = whats_new(connection, groups, config)
    text = build_digest(
        today=today,
        artist=config.artist.name,
        due=followups(parse_tracking(_read_text(config.paths.tracking)), tracking, today=today),
        news=news,
        scores=rank_groups(groups, config, current_year=today.year),
        contacts=demo_contacts(groups),
        bookings=ranking,
        dashboard_url=config.digest.dashboard_url,
        notify=config.digest.notify,
    )
    if args.output is None:
        print(text)
    else:
        args.output.write_text(text, encoding="utf-8")
        print(f"Digest written to {args.output}")
    return EXIT_OK


def _cmd_trello(_args: argparse.Namespace, config: Config) -> int:
    key, token = os.environ.get(TRELLO_KEY_ENV), os.environ.get(TRELLO_TOKEN_ENV)
    if not (config.trello.board_id and key and token):
        logger.info(
            "Trello sync skipped: set trello.board_id, %s and %s", TRELLO_KEY_ENV, TRELLO_TOKEN_ENV
        )
        return EXIT_OK
    items = trello_sync.items_from_tracking(
        parse_tracking(_read_text(config.paths.tracking)),
        parse_tracking(_read_text(config.paths.booking_tracking), BOOKING_TRACKING),
    )
    try:
        stats = trello_sync.sync(
            trello_sync.TrelloClient(key, token), config.trello.board_id, items
        )
    except trello_sync.TrelloError as exc:
        logger.error("Trello sync failed: %s", exc)
        return EXIT_NETWORK_ERROR
    lists = ", ".join(f"{name}: {n}" for name, n in trello_sync.count_by_list(items).items())
    print(
        f"Trello: {stats.created} created, {stats.updated} updated, "
        f"{stats.unchanged} unchanged ({lists or 'nothing tracked yet'})"
    )
    return EXIT_OK


def _booking_ranking(
    config: Config, today: date
) -> tuple[dict[str, list[BookingScore]], dict[str, Row], int]:
    """``(ranking by kind, booking tracking, number of events)`` from the bookings files."""
    paths = config.paths
    events = parse_events(_read_text(paths.events))
    artists = parse_artists(_read_text(paths.reference_artists))
    tracking = parse_tracking(_read_text(paths.booking_tracking), BOOKING_TRACKING)
    ranking = rank_bookings(events.values(), reference_keys(artists), config, today=today)
    return ranking, tracking, len(events)


def _rank_and_export_bookings(config: Config) -> None:
    """Rank promoters and clubs from the events files, print the top and export the CSV."""
    paths = config.paths
    ranking, tracking, events_count = _booking_ranking(config, date.today())
    artists = parse_artists(_read_text(paths.reference_artists))
    rows = booking_scores.export_rows(ranking, tracking)
    export.write_csv(paths.bookings_csv, rows, booking_scores.BOOKING_EXPORT_COLUMNS)
    print(f"Bookings: {events_count} events, {len(reference_keys(artists))} reference artists")
    for kind, title in ((PROMOTER, "promoters"), (VENUE, "clubs")):
        print(f"  Top {title}:")
        for rank, entry in enumerate(ranking[kind][:TOP_STATS], start=1):
            entity = entry.entity
            print(
                f"  {rank:>3}  {entry.score:>5.1f}  {len(entity.reference_artists):>3} refs  "
                f"{entity.name} ({entity.city or '?'})"
            )
    print(f"CSV: {len(rows)} rows written to {paths.bookings_csv}")


def _read_text(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _score_and_export(config: Config, scores: Sequence[LabelScore]) -> None:
    """Export the CSV and record today's snapshot (for "what's new")."""
    with closing(storage.connect(config.paths.database)) as connection:
        groups = load_groups(connection, config)
        record_snapshot(connection, scores, groups, today=date.today())
    overrides = manual_values(parse_tracking(_read_text(config.paths.tracking)))
    rows = export.export_csv(scores, config.paths.export_csv, overrides, demo_contacts(groups))
    _print_ranking(scores, TOP_SCORE)
    print(f"CSV: {rows} rows written to {config.paths.export_csv}")


def _collect_sources(args: argparse.Namespace, config: Config, sources: Sequence[str]) -> int:
    """Run the given collectors, printing a summary for each; return how many failed."""
    token = os.environ.get(DISCOGS_TOKEN_ENV) or None
    if not token and DISCOGS_SOURCES.intersection(sources):
        logger.warning(
            "%s is not set: using anonymous Discogs access (slower, 25 requests/min)",
            DISCOGS_TOKEN_ENV,
        )
    client = build_client(config, use_cache=not args.no_cache, discogs_token=token)
    failures = 0
    with closing(storage.connect(config.paths.database)) as connection:
        for source in sources:
            try:
                if source == "bandcamp":
                    summary = _collect_bandcamp(client, connection, config, args.limit_fans)
                elif source == "discogs":
                    summary = _collect_discogs(client, connection, config, token)
                elif source == "enrich":
                    summary = _collect_enrichment(client, connection, config, token)
                else:
                    summary = _collect_tracked(client, connection, config, token)
            except NetworkError as exc:
                logger.error("%s collection failed: %s", source, exc)
                failures += 1
            else:
                print(summary)
    return failures


def _collect_bandcamp(
    client: PoliteClient, connection: sqlite3.Connection, config: Config, limit_fans: int | None
) -> str:
    run = bandcamp.collect(client, connection, config.bandcamp, limit_fans=limit_fans)
    return (
        f"Bandcamp: {run.fans_total} fans ({run.fans_ok} ok, {run.fans_private} private, "
        f"{run.fans_error} errors), {run.items} items stored"
    )


def _collect_discogs(
    client: PoliteClient, connection: sqlite3.Connection, config: Config, token: str | None
) -> str:
    run = discogs.collect(client, connection, config.discogs, token)
    return (
        f"Discogs: {run.queries} queries ({run.failed_queries} failed), "
        f"{run.releases} unique releases stored"
    )


def _collect_enrichment(
    client: PoliteClient, connection: sqlite3.Connection, config: Config, token: str | None
) -> str:
    run = enrich.collect(client, connection, config, token)
    return (
        f"Enrichment: {run.accounts} accounts ({run.profiles} profiles, "
        f"{run.discogs_matches} Discogs matches, {run.failures} failures), "
        f"{run.releases} label releases stored"
    )


def _collect_tracked(
    client: PoliteClient, connection: sqlite3.Connection, config: Config, token: str | None
) -> str:
    run = tracked.collect(client, connection, config, token)
    return (
        f"Tracked labels: {run.labels} ({run.resolved} resolved, "
        f"{run.discogs_matches} on Discogs), {run.releases} releases stored"
    )


def _cmd_stats(_args: argparse.Namespace, config: Config) -> int:
    with closing(storage.connect(config.paths.database)) as connection:
        counts = storage.table_counts(connection)
    width = max(len(table) for table in counts)
    print(f"Database: {config.paths.database}")
    for table, count in counts.items():
        print(f"  {table:<{width}}  {count}")
    print()
    _print_ranking(_rank(config), TOP_STATS)
    return EXIT_OK


def _rank(config: Config) -> list[LabelScore]:
    with closing(storage.connect(config.paths.database)) as connection:
        return rank_labels(connection, config, current_year=date.today().year)


def _print_ranking(scores: Sequence[LabelScore], limit: int) -> None:
    print(f"{len(scores)} labels ranked. Top {min(limit, len(scores))}:")
    print(f"  {'#':>3}  {'score':>5}  {'fans':>4}  {'rel.':>4}  {'region':<7}  label")
    for rank, entry in enumerate(scores[:limit], start=1):
        s = entry.signals
        flags = [
            name
            for name, on in (("tracked", s.tracked), ("already released", s.already_released))
            if on
        ]
        flag = "".join(f"  [{name}]" for name in flags)
        print(
            f"  {rank:>3}  {entry.score:>5.1f}  {s.fan_overlap:>4}  {s.scene_releases:>4}  "
            f"{s.region:<7}  {s.display_name} ({'+'.join(s.sources)}){flag}"
        )


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return number


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, load the config and run the selected command."""
    args = build_parser().parse_args(argv)
    load_dotenv(Path(args.config).resolve().parent / ".env")
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        logger.error("configuration error: %s", exc)
        return EXIT_CONFIG_ERROR
    handler: Command = args.handler
    return handler(args, config)
