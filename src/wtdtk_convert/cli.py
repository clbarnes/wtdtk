import logging
from argparse import ArgumentParser
from pathlib import Path

from .remote import (
    GERBI_S3_ACCESS_KEY_ID_VAR,
    GERBI_S3_BASE_PREFIX,
    GERBI_S3_SECRET_ACCESS_KEY_VAR,
    upload_directory,
)

logger = logging.getLogger(__name__)


def upload_directory_cli(raw: list[str] | None = None) -> None:
    """Upload a local directory to GerBI S3 from the command line."""
    parser = ArgumentParser(
        description=(
            "Upload a directory to GerBI S3. Set your credentials in the required "
            f"environment variables {GERBI_S3_ACCESS_KEY_ID_VAR} and "
            f"{GERBI_S3_SECRET_ACCESS_KEY_VAR}."
        )
    )
    parser.add_argument("source_path", type=Path, help="local directory to upload")
    parser.add_argument(
        "target_prefix", help=f"destination prefix relative to {GERBI_S3_BASE_PREFIX}"
    )
    parser.add_argument(
        "--delete-target",
        "-d",
        action="store_true",
        help="delete files under the target prefix that are absent from the source",
    )
    parser.add_argument(
        "--no-progress", "-P", action="store_true", help="do not show the progress bars"
    )
    parser.add_argument(
        "--parallel",
        "-p",
        type=int,
        default=20,
        help="maximum concurrent uploads (default: %(default)s)",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="count",
        default=1,
        help="increase logging verbosity (can be given multiple times)",
    )
    args = parser.parse_args(raw)
    if not args.source_path.is_dir():
        parser.error(f"not a directory: {args.source_path}")
    if args.parallel < 1:
        parser.error("--parallel must be positive")
    if args.delete_target and not args.target_prefix.strip("/"):
        parser.error("--delete-target requires a non-empty target prefix")

    logging.basicConfig(level=logging.DEBUG if args.verbose > 1 else logging.INFO)
    result = upload_directory.sync(
        args.source_path,
        args.target_prefix,
        delete_target=args.delete_target,
        parallel=args.parallel,
        progress=not args.no_progress,
    )
    logger.info(
        "Uploaded %d files (%d bytes); deleted %d files (%d bytes)",
        result.sent_files,
        result.sent_bytes,
        result.deleted_files,
        result.deleted_bytes,
    )
