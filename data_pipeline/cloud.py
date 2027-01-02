"""Runs on AWS Lambda when a new store file arrives in S3.

The file is a zip with the files that data_pipeline.generate makes. They get the same checks
as on our own computer, and a file with too many bad rows changes nothing.
"""

import logging
import os
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import unquote, unquote_plus, urlsplit
from zipfile import ZipFile

import psycopg

from data_pipeline.load import check_is_safe, load
from data_pipeline.quality import TABLES, check_folder
from groceryassist.logs import log_step, setup_logging

logger = logging.getLogger("data_pipeline.cloud")

MOST_BYTES = 200_000_000  # unpacked. A small zip can hide a huge file.
MOST_REJECTED = 10  # percent, the same as data_pipeline.load


def aws(service: str) -> Any:
    import boto3  # Lambda brings it. Nothing else needs it.

    return boto3.client(service)


@lru_cache
def database_url() -> str:
    """Kept encrypted by AWS. It is not in the function's settings, which more people see."""
    found = aws("ssm").get_parameter(Name=os.environ["DATABASE_PARAMETER"], WithDecryption=True)
    return str(found["Parameter"]["Value"])


def unpack(file: Path, folder: Path) -> None:
    """Take only the files we expect, so a zip cannot write anywhere else."""
    with ZipFile(file) as packed:
        names = [f"{table}.csv" for table in TABLES]
        if sum(packed.getinfo(name).file_size for name in names) > MOST_BYTES:
            raise ValueError("the unpacked files are too large")
        for name in names:
            packed.extract(name, folder)


def load_file(bucket: str, key: str) -> None:
    with log_step(logger, "load_from_s3") as details, TemporaryDirectory() as temporary:
        folder = Path(temporary)
        file = folder / "store.zip"
        aws("s3").download_file(bucket, key, str(file))
        unpack(file, folder)
        results = check_folder(folder)
        details["rows_read"] = sum(result.read for result in results.values())
        details["rows_rejected"] = sum(len(result.rejected) for result in results.values())
        check_is_safe(results, MOST_REJECTED)
        with psycopg.connect(database_url(), connect_timeout=15) as connection:
            load(connection, results)


def handler(event: dict[str, Any], _: object) -> None:
    """An error here makes Lambda report a failure, which sends us an email."""
    password = unquote(urlsplit(database_url()).password or "")
    setup_logging("INFO", [password] if password else [])
    for record in event["Records"]:
        # S3 writes names the way web addresses do, with + for a space.
        load_file(record["s3"]["bucket"]["name"], unquote_plus(record["s3"]["object"]["key"]))
