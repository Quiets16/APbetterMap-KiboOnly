# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = [
    ('bsm/web', 'bsm/web'),
    ('assets/app.ico', 'assets'),
    ('assets/refresh_guide.jpg', 'assets'),
    ('assets/special_kibo.png', 'assets'),
]
binaries = []
hiddenimports = [
    'winrt.windows.media.ocr',
    'winrt.windows.globalization',
    'winrt.windows.graphics.imaging',
    'winrt.windows.security.cryptography',
    'winrt.windows.storage.streams',
    'winrt.windows.foundation',
    'winrt.windows.foundation.collections',
]
tmp_ret = collect_all('winrt')
datas += [
    d for d in tmp_ret[0]
    if not d[1].replace('\\', '/').lower().startswith('winrt/__pyinstaller')
    and '.dist-info' not in d[1].replace('\\', '/').lower()
]
binaries += tmp_ret[1]
hiddenimports += [h for h in tmp_ret[2] if not h.startswith('winrt.__pyinstaller')]


a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'unittest',
        'pydoc',
        'doctest',
        'difflib',
        'pdb',
        'bdb',
        'sqlite3',
        'xmlrpc',
        'ftplib',
        'imaplib',
        'poplib',
        'smtplib',
        'venv',
        'ensurepip',
        'decimal',
        '_decimal',
        'bz2',
        '_bz2',
        'lzma',
        '_lzma',
        'xml',
        'pyexpat',
        '_elementtree',
        'tkinter.test',
        'numpy.testing',
        'numpy.f2py',
        'numpy.polynomial',
        'numpy.random',
        'numpy.fft',
        'numpy.ma',
        'numpy.ctypeslib',
        'psutil',
        'PIL._avif',
        'PIL.AvifImagePlugin',
        'PIL._webp',
        'PIL.WebPImagePlugin',
        'PIL._imagingcms',
        'PIL.ImageCms',
        'PIL._imagingft',
        'PIL.ImageQt',
        'PIL.ImageShow',
        'PIL.ImageWin',
        'PIL.ImageGrab',
        'winrt.__pyinstaller',
        '_hashlib',
        'ssl',
        '_ssl',
    ],
    noarchive=False,
    optimize=1,
)

_KEEP_TCL_ENCODINGS = {
    'ascii.enc', 'cp1252.enc', 'cp936.enc', 'iso8859-1.enc', 'utf-8.enc',
    'gb2312.enc', 'gb12345.enc', 'euc-cn.enc', 'symbol.enc', 'dingbats.enc',
}

def _drop_binary(item):
    dest = item[0].replace('\\', '/').lower()
    return (
        'opencv_videoio_ffmpeg' in dest
        or dest.startswith('pil/_avif')
        or dest.startswith('pil/_webp')
        or dest.startswith('pil/_imagingcms')
        or dest.startswith('pil/_imagingft')
        or dest.startswith('numpy/random/')
        or dest.startswith('numpy/fft/')
        or dest in ('_decimal.pyd', '_bz2.pyd', '_lzma.pyd', 'pyexpat.pyd', '_elementtree.pyd')
        or 'libcrypto-3' in dest
        or dest.startswith('_hashlib')
    )

def _drop_data(item):
    dest = item[0].replace('\\', '/').lower()
    if (
        dest.endswith('.pyi')
        or dest.endswith('/py.typed')
        or dest == 'py.typed'
        or '.dist-info/' in dest
        or dest.startswith('winrt/__pyinstaller/')
        or dest.startswith('_tcl_data/tzdata/')
        or dest.startswith('_tcl_data/msgs/')
        or dest.startswith('_tk_data/msgs/')
        or dest.startswith('_tk_data/demos/')
        or dest.startswith('_tk_data/images/')
    ):
        return True
    if dest.startswith('_tcl_data/encoding/'):
        return dest.rsplit('/', 1)[-1] not in _KEEP_TCL_ENCODINGS
    return False

a.binaries = [b for b in a.binaries if not _drop_binary(b)]
a.datas = [d for d in a.datas if not _drop_data(d)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='APbetterMap-KiboOnly',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/app.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='APbetterMap-KiboOnly',
)
