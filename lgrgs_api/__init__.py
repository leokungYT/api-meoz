# -*- coding: utf-8 -*-
"""Headless LINE Rangers protocol client and bot flows.

Two independent halves:

* ``client``  - HTTP transport + endpoints recovered from a real capture
* ``flows``   - session storage and the bot routines built on top of it

The screen-tapping bot in ``src/`` still owns account *creation* (guest signup
needs the Trident HMAC, which is not reproduced here). Once an account has been
logged in once, this package can drive it without an emulator.
"""

__all__ = ["client", "flows", "capture", "analysis"]
