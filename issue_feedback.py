"""Only public version information is needed to populate a GitHub form."""

from pathlib import Path

import yaml

VERSION = str(
    yaml.safe_load(Path(__file__).with_name("metadata.yaml").read_text("utf8"))[
        "version"
    ]
)
