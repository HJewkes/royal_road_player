#!/usr/bin/env python3
"""Build the podcast feed(s) from exports and (when configured) push to R2.

Always writes each series' feed.xml to a local staging dir so it's inspectable
without any cloud setup. If AUDIOBOOK_DELIVERY_BASE_URL and the four R2_* settings
are present, it also uploads any new or changed chapter mp3s plus the freshly
built feeds to the R2 bucket — the always-on host the phone's podcast app pulls
from. Safe to run on every export: uploads are incremental (an mp3 whose bytes
already match the stored object is skipped) and feeds are small.

Refuses the whole run (exit 1, nothing uploaded) when any feed would drop a live
episode, when a local mp3 would replace a newer stored one, or when the live state
can't be read. Intended exceptions must be named, exactly as the refusal prints them.

Usage:
  publish_feed.py            # build locally; upload if configured
  publish_feed.py --no-upload  # build locally only
  publish_feed.py --dry-run    # list drops, replacements and uploads; upload
                               # nothing (exit 1 if a real run would be refused)
  publish_feed.py --allow-drop GUID[,GUID...]   # these may leave a feed
  publish_feed.py --allow-replace KEY[,KEY...]  # an older local mp3 may overwrite these
  publish_feed.py --replace MANIFEST.json       # re-renders that take over a live episode

A re-render exported as "... - Chapter N r2.mp3" is published at chapter-NNN-r2.mp3
under a new GUID, in place of "... - Chapter N.mp3". The manifest lists each one as
{"series", "book", "chapter", "old_guid", "new_object_key"}; old_guid and
new_object_key are written as in the feed's <guid>, without the delivery prefix.
The old object stays in the bucket: this script never deletes anything.
"""
import argparse
import hashlib
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
BACKEND = SCRIPTS.parent / "backend"
sys.path.insert(0, str(BACKEND))

from src.config import get_settings  # noqa: E402
from src.delivery.feed import (  # noqa: E402
    build_all_feeds,
    build_collection_feed,
    discover_episodes,
    feed_key_for,
    prefixed,
    slugify,
)
from src.delivery.publish_guard import (  # noqa: E402
    FeedCheck,
    RemoteObject,
    Replacement,
    check_feed,
    describe,
    is_remote_newer,
)
from src.delivery.replace_manifest import (  # noqa: E402
    ManifestError,
    Swap,
    load_manifest,
    missing_swaps,
)


def _local_feed_dir(settings) -> Path:
    return settings.exports_dir.parent / "feeds"


def _build_feeds(settings, base_url: str, prefix: str) -> dict[str, str]:
    """Map every feed key to its XML.

    With a collection configured, its member series do not get standalone feeds
    — they ARE the collection. The collection feed is published at its own key
    and at each configured alias (an existing subscription URL), so the same XML
    can appear more than once by design.
    """
    members = settings.delivery_collection_series
    feeds = {
        slug: xml
        for slug, xml in build_all_feeds(
            settings.exports_dir, base_url, settings.delivery_author, prefix
        ).items()
        if slug not in members
    }

    if not members:
        return feeds

    collection_slug = slugify(settings.delivery_collection_title)
    xml = build_collection_feed(
        settings.exports_dir,
        settings.delivery_collection_title,
        members,
        base_url,
        settings.delivery_author,
        prefix,
        feed_slug=collection_slug,
    )
    if xml:
        for key in [collection_slug, *settings.delivery_collection_aliases]:
            feeds[key] = xml
    return feeds


def _upload_configured(settings) -> bool:
    return bool(
        settings.delivery_base_url
        and settings.r2_bucket
        and settings.r2_endpoint_url
        and settings.r2_access_key_id
        and settings.r2_secret_access_key
    )


def _r2_client(settings):
    import boto3  # lazy — only needed when uploading

    return boto3.client(
        "s3",
        endpoint_url=settings.r2_endpoint_url,
        aws_access_key_id=settings.r2_access_key_id,
        aws_secret_access_key=settings.r2_secret_access_key,
        region_name="auto",
    )


def _remote_objects(client, bucket: str) -> dict[str, RemoteObject]:
    """Map every stored key to its metadata so changed files can be spotted."""
    objects: dict[str, RemoteObject] = {}
    token = None
    while True:
        kw = {"Bucket": bucket}
        if token:
            kw["ContinuationToken"] = token
        resp = client.list_objects_v2(**kw)
        for o in resp.get("Contents", []):
            objects[o["Key"]] = RemoteObject(
                o.get("Size", -1), str(o.get("ETag", "")).strip('"'), o.get("LastModified")
            )
        if not resp.get("IsTruncated"):
            break
        token = resp.get("NextContinuationToken")
    return objects


def _file_md5(path: Path) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _needs_upload(local_path: Path, remote: RemoteObject | None) -> bool:
    """True when the local mp3 differs from what the bucket already holds.

    A re-exported chapter keeps its object key, so key presence alone can't
    decide this — comparing content is what makes a corrected episode reach the
    phone. R2 sets the ETag of a single-part put to the body's MD5 hex, which is
    what we upload with; a multipart ETag carries a '-<parts>' suffix that is not
    an MD5 of the whole body, so there we fall back to comparing size only.
    """
    if remote is None:
        return True
    size, etag, _modified = remote
    if size != local_path.stat().st_size:
        return True
    if not etag or "-" in etag:
        return False
    return etag.lower() != _file_md5(local_path)


def find_key_collisions(episodes_by_slug: dict) -> dict[str, list[Path]]:
    """Object keys that more than one local file claims.

    Two exports of the same chapter under different book titles collide on one
    key. Because their bytes differ, whichever the walk reaches last wins and
    `_needs_upload` is true again on the next run, so the pair re-uploads forever.
    Seen live: a Book 5 chapter 1 left over from a malformed book title
    ("creating LitRPG and Progression Fantasy novels") shadowing the corrected
    export, re-uploading ~27 MB on every publish.
    """
    by_key: dict[str, list[Path]] = {}
    for episodes in episodes_by_slug.values():
        for ep in episodes:
            by_key.setdefault(ep.object_key, []).append(ep.path)
    return {k: v for k, v in by_key.items() if len(v) > 1}


def _warn_on_key_collisions(episodes_by_slug: dict) -> None:
    for key, paths in sorted(find_key_collisions(episodes_by_slug).items()):
        print(f"WARNING: {len(paths)} local files map to {key} — they will "
              f"re-upload or be refused on every run until one is removed:", file=sys.stderr)
        for p in sorted(paths):
            print(f"    {p.name}", file=sys.stderr)


def _pending_mp3s(all_episodes: dict, existing: dict, prefix: str) -> list[tuple[str, Path, bool]]:
    """(key, local path, replaces an existing object) for every mp3 that differs from R2."""
    pending = []
    for episodes in all_episodes.values():
        for ep in episodes:
            key = prefixed(ep.object_key, prefix)
            remote = existing.get(key)
            if _needs_upload(ep.path, remote):
                pending.append((key, ep.path, remote is not None))
    return pending


def _replacements(pending: list, existing: dict, allow_replace: list[str]) -> list[Replacement]:
    return [
        Replacement(key, is_remote_newer(path, existing[key]), key in allow_replace)
        for key, path, replaces in pending if replaces
    ]


def _report_checks(checks: list[FeedCheck], refused: bool, dry_run: bool) -> None:
    out = sys.stdout if dry_run else sys.stderr
    if dry_run or refused:
        for check in checks:
            print("\n".join(describe(check)), file=out)
    if refused:
        verdict = "Dry run — a real run would be REFUSED" if dry_run else "Publish REFUSED"
        print(f"{verdict}; nothing uploaded. If every refused drop or replacement is "
              "intended, name it with --allow-drop / --allow-replace / --replace.", file=out)


def _report_missing_swaps(missing: list[Swap], dry_run: bool) -> None:
    out = sys.stdout if dry_run else sys.stderr
    for swap in missing:
        print(f"REFUSED, --replace names {swap.old_guid} -> {swap.new_object_key}, but no export "
              f"of {swap.series} book {swap.book} chapter {swap.chapter} has that key", file=out)


def _print_dry_run(pending: list, feed_keys: list[str]) -> None:
    for key, _path, replaces in pending:
        print(f"would {'replace' if replaces else 'upload'} mp3: {key}")
    for key in feed_keys:
        print(f"would upload feed: {key}")
    replaced = sum(1 for *_, replaces in pending if replaces)
    print(f"Dry run — {len(pending) - replaced} new mp3(s), {replaced} to replace, "
          f"{len(feed_keys)} feed(s); nothing uploaded.")


def _write_local_feeds(settings, feeds: dict[str, str], base_url: str, prefix: str) -> None:
    feed_dir = _local_feed_dir(settings)
    for slug, xml in feeds.items():
        out = feed_dir / slug / "feed.xml"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(xml)
        print(f"feed: {out}  ->  {base_url}/{prefixed(feed_key_for(slug), prefix)}")


def _upload(client, bucket: str, pending: list, feeds: dict[str, str], prefix: str) -> None:
    for key, path, replaces in pending:
        with open(path, "rb") as fh:
            client.put_object(Bucket=bucket, Key=key, Body=fh, ContentType="audio/mpeg")
        print(f"{'re-uploaded' if replaces else 'uploaded'} mp3: {key}")

    for slug, xml in feeds.items():
        key = prefixed(feed_key_for(slug), prefix)
        client.put_object(
            Bucket=bucket, Key=key,
            Body=xml.encode("utf-8"), ContentType="application/rss+xml",
        )
        print(f"uploaded feed: {key}")

    replaced = sum(1 for *_, replaces in pending if replaces)
    print(f"Done — {len(pending) - replaced} new mp3(s), {replaced} re-uploaded, "
          f"{len(feeds)} feed(s).")


def _comma_list(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def _manifest(value: str) -> list[Swap]:
    try:
        return load_manifest(Path(value))
    except ManifestError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--no-upload", action="store_true",
                        help="build locally only")
    parser.add_argument("--dry-run", action="store_true",
                        help="list drops, replacements and uploads; upload nothing")
    parser.add_argument("--allow-drop", action="extend", type=_comma_list, default=[],
                        metavar="GUID[,GUID...]",
                        help="live GUIDs that may leave a feed (repeatable)")
    parser.add_argument("--allow-replace", action="extend", type=_comma_list, default=[],
                        metavar="KEY[,KEY...]",
                        help="object keys an older local mp3 may overwrite (repeatable)")
    parser.add_argument("--replace", type=_manifest, default=[], metavar="MANIFEST.json",
                        help="live GUIDs that re-rendered chapters replace under a new key")
    return parser.parse_args(argv)


def _skip_reason(settings, no_upload: bool) -> str:
    reasons = []
    if no_upload:
        reasons.append("--no-upload was given")
    if not _upload_configured(settings):
        reasons.append("delivery is not configured")
    return " and ".join(reasons)


def _check_feeds(client, args, bucket: str, feeds: dict[str, str], prefix: str,
                 replacements: list[Replacement]) -> list[FeedCheck]:
    return [
        check_feed(client, bucket, prefixed(feed_key_for(slug), prefix), xml, prefix,
                   replacements, args.allow_drop, args.replace)
        for slug, xml in feeds.items()
    ]


def _publish(settings, args: argparse.Namespace, feeds: dict[str, str], prefix: str) -> int:
    """Check everything against R2, then upload all of it or none of it."""
    bucket = settings.r2_bucket
    try:
        client = _r2_client(settings)
        existing = _remote_objects(client, bucket)
    except Exception as exc:  # missing boto3, bad creds, network
        print(f"Publish REFUSED — R2 client/list failed: {exc}", file=sys.stderr)
        return 1

    all_episodes = discover_episodes(settings.exports_dir)
    _warn_on_key_collisions(all_episodes)
    pending = _pending_mp3s(all_episodes, existing, prefix)
    replacements = _replacements(pending, existing, args.allow_replace)
    checks = _check_feeds(client, args, bucket, feeds, prefix, replacements)
    missing = missing_swaps(args.replace, [ep for eps in all_episodes.values() for ep in eps])
    refused = bool(missing) or any(item.refused for item in [*checks, *replacements])
    _report_missing_swaps(missing, args.dry_run)
    _report_checks(checks, refused, args.dry_run)
    if refused:
        return 1
    if args.dry_run:
        _print_dry_run(pending, [check.key for check in checks])
        return 0

    _upload(client, bucket, pending, feeds, prefix)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    settings = get_settings()
    dry_run = args.dry_run
    do_upload = not args.no_upload and _upload_configured(settings)

    base_url = settings.delivery_base_url or "https://REPLACE-ME.example"
    prefix = settings.delivery_path_prefix
    feeds = _build_feeds(settings, base_url, prefix)

    # Always write feeds locally for inspection.
    _write_local_feeds(settings, feeds, base_url, prefix)

    if not feeds:
        print("No exported chapters found — nothing to publish.")
        return 0

    if not do_upload:
        if dry_run:
            print(f"Dry run — {_skip_reason(settings, args.no_upload)}, so nothing was compared "
                  "against R2 and nothing was uploaded.")
        if not _upload_configured(settings):
            print("Delivery not configured (set AUDIOBOOK_DELIVERY_BASE_URL + R2_*); "
                  "built feeds locally only.")
        return 0

    return _publish(settings, args, feeds, prefix)


if __name__ == "__main__":
    sys.exit(main())
