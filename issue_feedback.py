"""Only public version information is needed to populate a GitHub form."""
import re
from pathlib import Path

VERSION=re.search(r"(?m)^version:\s*(\S+)",Path(__file__).with_name("metadata.yaml").read_text("utf8")).group(1)
