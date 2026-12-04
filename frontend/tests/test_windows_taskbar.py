"""Exercise the real Explorer window properties, without paid services."""

import sys
from pathlib import Path

import pytest
from PySide6.QtWidgets import QWidget

from buddy_desktop.windows_taskbar import configure_taskbar


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell property store")
def test_native_taskbar_icon_resource_and_identity(qapp):
    if qapp.platformName() != "windows":
        pytest.skip("Requires native Windows Qt handles")
    from win32com.propsys import propsys, pscon

    window = QWidget()
    try:
        configure_taskbar(window)
        store = propsys.SHGetPropertyStoreForWindow(int(window.winId()), propsys.IID_IPropertyStore)
        assert store.GetValue(pscon.PKEY_AppUserModel_ID).GetValue() == "org.buddy.desktop"
        icon = store.GetValue(pscon.PKEY_AppUserModel_RelaunchIconResource).GetValue()
        assert icon.endswith("Buddy.ico,0")
        assert Path(icon[:-2]).is_file()
    finally:
        window.close()
