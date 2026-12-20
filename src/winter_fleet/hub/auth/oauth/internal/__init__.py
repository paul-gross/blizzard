"""OAuth provider conformers — package-private (``bzh:dependency-inversion``).

Everything here is confined to ``hub/auth/oauth/`` and must not be imported from
outside it; a consumer depends on :class:`~winter_fleet.hub.auth.oauth.provider.IOAuthProvider`
instead. All ``httpx2``/JWT/provider-wire-shape knowledge is confined here.
"""

from __future__ import annotations
