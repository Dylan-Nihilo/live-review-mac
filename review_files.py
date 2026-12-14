"""Publish local evidence artifacts only after a complete, successful run."""
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


@contextmanager
def new_directory(destination):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise FileExistsError(f"输出目录已有内容，请另选目录：{destination}")
    with TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp) / "output"
        stage.mkdir()
        yield stage
        stage.rename(destination)


@contextmanager
def new_file(destination):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(f"文件已存在，请另选输出文件：{destination}")
    with TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp) / destination.name
        yield stage
        # A concurrent run cannot replace an already published result.
        os.link(stage, destination)
