"""Named-check vocabulary shared by configuration and its wire views."""

import re
from typing import Literal

CheckScope = Literal["repository", "link", "workspace"]
CheckPolicy = Literal["always", "changed"]
CheckField = Literal["slug", "command", "policy", "If-Match"]


def valid_check_slug(slug: object) -> bool:
    return isinstance(slug, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]*", slug) is not None
