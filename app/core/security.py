"""
Reserved for authentication/authorization concerns (e.g. JWT decoding,
password hashing, API key validation, OAuth2 scopes).

Why this file is currently empty
-----------------------------------
This project's spec covers Product CRUD, filtering, pagination, and
error handling — it does not define any authentication requirement (no
login endpoint, no user model, no protected routes). Rather than build
speculative auth infrastructure nothing in this API actually uses (which
would violate the project's own "don't build for hypothetical future
requirements" principle), this file is kept as an intentional, documented
placeholder in the folder structure it belongs in.

If/when authentication is added, this is where it would live: e.g. a
`get_current_user` FastAPI dependency (parallel to `get_db` in
core/database.py) that validates a JWT from the `Authorization` header and
that routes could require via `Depends(get_current_user)` — following the
exact same dependency-injection pattern already used throughout this
project (see api/dependencies.py).
"""
