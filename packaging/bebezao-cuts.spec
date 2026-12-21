# PyInstaller — executável Bebezão Cuts do fork (Linux e Windows).
#
# Um arquivo só (onefile): Python stdlib + ui/presets/assets + yt-dlp
# + ffmpeg/ffprobe embutidos (pasta bin/, baixada pelo workflow antes
# do build; sem ela, o executável usa o ffmpeg do PATH). Clique duplo
# abre o navegador (packaging/launcher.py). Dados do usuário vão p/
# bebezao-cuts-dados/ ao lado do executável.
# Whisper/YOLO seguem opcionais fora do executável (código-fonte).
#
# Build local:  pip install pyinstaller yt-dlp
#               pyinstaller packaging/bebezao-cuts.spec
# Sai em dist/bebezao-cuts(.exe).
import os

ROOT = os.path.dirname(os.path.abspath(SPECPATH)) if 'SPECPATH' in globals() else os.getcwd()

datas = [
    (os.path.join(ROOT, 'ui'), 'ui'),
    (os.path.join(ROOT, 'presets'), 'presets'),
    (os.path.join(ROOT, 'assets'), 'assets'),
    (os.path.join(ROOT, 'LICENSE'), '.'),
]
# yt-dlp carrega extratores dinamicamente — sem coletar os
# submódulos, importar do YouTube quebraria no executável. Se o
# yt-dlp não estiver instalado no build, segue sem ele (a UI avisa).
try:
    from PyInstaller.utils.hooks import collect_submodules
    yt_hidden = collect_submodules('yt_dlp')
except Exception:
    yt_hidden = []

binaries = []
bin_dir = os.path.join(ROOT, 'bin')
if os.path.isdir(bin_dir):
    for name in sorted(os.listdir(bin_dir)):
        binaries.append((os.path.join(bin_dir, name), 'bin'))

a = Analysis(
    [os.path.join(ROOT, 'packaging', 'launcher.py')],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=yt_hidden,
    excludes=['faster_whisper', 'whisper', 'ultralytics', 'torch',
              'onnxruntime', 'tkinter'],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name='bebezao-cuts',
    debug=False, strip=False, upx=False,
    console=True,  # terminal mostra logs/erros; fechar = encerrar
)
