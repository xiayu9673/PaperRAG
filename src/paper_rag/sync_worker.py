"""Detached local sync. Claim a request from the configured library exactly once."""

from __future__ import annotations

import argparse
from contextlib import closing

from .config import load_config
from .indexer import DualKnowledgeEngine
from .sync_jobs import execute


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--index", required=True)
    parser.add_argument("--task-id", required=True)
    args = parser.parse_args()
    config = load_config(args.config)
    if not config.config_path.is_file() or str(config.index_dir) != args.index:
        raise SystemExit(1)
    with closing(DualKnowledgeEngine(config)) as engine:
        execute(engine, args.task_id)


if __name__ == "__main__":
    main()
