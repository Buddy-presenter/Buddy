"""Explicit Windows shell branding for packaged and Python-hosted windows."""

import logging
import sys
from importlib import import_module
from importlib.resources import files

from PySide6.QtWidgets import QWidget


def configure_taskbar(window: QWidget) -> None:
    """Give Explorer a persistent icon resource instead of Python's executable icon."""
    if sys.platform != "win32":
        return
    try:
        propsys = import_module("win32com.propsys.propsys")
        pscon = import_module("win32com.propsys.pscon")

        store = propsys.SHGetPropertyStoreForWindow(int(window.winId()), propsys.IID_IPropertyStore)
        icon = str(files("buddy_desktop").joinpath("assets", "Buddy.ico")) + ",0"
        # Relaunch properties must precede the explicit window AppUserModelID.
        store.SetValue(pscon.PKEY_AppUserModel_RelaunchIconResource, propsys.PROPVARIANTType(icon))
        store.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType("org.buddy.desktop"))
        store.Commit()
    except Exception:
        # Shell integration must never prevent the presentation app opening.
        logging.getLogger(__name__).warning(
            "Could not configure Buddy taskbar branding", exc_info=True
        )
