# Authentication (`auth`)

| Field | Value |
|---|---|
| **Capability ID** | `auth` |
| **Service Package** | `middleware/src/services/auth/` |
| **Frontend View** | `frontend/src/components/dialogs/LoginDialog.tsx` |
| **Contract Schema** | `contracts/schemas/capability/auth.json` |
| **Contract SHA-256** | `72da6c526917c64cab475d490896355519cb359da44b9cb44accbca6da0ddbf3` |

## Overview

`auth.unlock` opens the C++ vault session inside the sidecar process and stores the live `VaultManager` on `SidecarServer`. `auth.lock` calls `VaultManager.shutdown` (`backend.vault.lock`) and drops that reference. `auth.status` reports the live session: `unlocked` is a real boolean, and `reason` is `C++ vault session locked` or `C++ vault session open`. The password is a JSON-RPC parameter only. Results do not contain the password, the key, or a session handle. A missing `backend.vault` module returns `success: false` and does not mark the session open. The React login flag is not this session.

On success `auth.unlock` also loads the API credential files into the vault and returns the saved preference `profiles` and the loaded `credentials` file names (never their contents). `auth.guest` opens a volatile session: an empty name makes an anonymous `guest_xxxxxxxx` account, and account-scope settings and window prefs stay off disk. `auth.apply_profile` applies `Default`, `Previous Profile` or a saved profile and returns the resulting `theme` and `tab_configurations`.

## Public Surface

- **Python (`middleware/src/services/auth/`):** `auth_status`, `open_live_session`, `VaultHub` (`guest`, `apply_profile`).
- **Sidecar:** `auth.status`, `auth.unlock`, `auth.lock`, `auth.guest`, `auth.apply_profile`.
- **HostClient:** `authStatus`, `authUnlock`, `authLock`, `authGuest`, `authApplyProfile`.
- **C++ Native Entrypoints:** `backend.vault.unlock`, `backend.vault.unlock_raw`, `backend.vault.lock`, `backend.vault.is_unlocked`.

## Contract & Routing

- **JSON Schema:** `contracts/schemas/capability/auth.json`
- **Methods:** `auth.status`, `auth.unlock`, `auth.lock`, `auth.guest`, `auth.apply_profile`
- **Events:** none

## Accessibility & Known Gaps

- **Keyboard parity:** the account field, password field, Create Account, and Login are in the tab order. Enter submits login.
- **Screen-reader notes & known gaps:** a failed unlock is an alert. Create-account still uses the existing vault create flow, then `auth.unlock` so the sidecar holds the session.

## Verification

```bash
source .venv/bin/activate
PYTHONPATH=. pytest middleware/test/services/test_auth.py middleware/test/services/test_auth_guest_profiles.py middleware/test/sidecar/test_auth_dispatch.py -q
python middleware/validation/check_docs_freshness.py
```
