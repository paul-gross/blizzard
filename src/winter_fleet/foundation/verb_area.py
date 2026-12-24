"""Where a tenant verb can be held — in a project as well as across the tenant, or only across the tenant."""

from __future__ import annotations

from typing import Literal

VerbArea = Literal["project", "tenant"]
