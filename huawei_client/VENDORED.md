# Source

The code in this folder was copied from this project:

- Project: https://github.com/vmakeev/huawei_mesh_router
- Version: v0.9.3.2
- Commit: 440b6c776bbc8e4dbb8dc18d39f4111abe6a2b24
- Folder: `custom_components/huawei_mesh_router/client/`
- License: MIT (`LICENSE-huawei_mesh_router.md`)

## Changes

1. `crypto.py`: the login nonce comes from `secrets.token_bytes` instead of `random.randbytes` (cryptographically secure).
2. `__init__.py` was added to make the folder a package.

The rest of the code is identical to the original. To update, copy the same folder from a newer version and
apply these changes again.
